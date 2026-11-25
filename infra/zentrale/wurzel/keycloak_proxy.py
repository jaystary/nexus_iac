#!/usr/bin/env python3
"""CONNECT proxy on 127.0.0.1 that lets only Keycloak's Service name through to a local kubectl port-forward.

usage: keycloak_proxy.py TARGET_PORT | --context CONTEXT   (prints the port it listens on, then serves until killed)

The Keycloak provider verifies the server certificate, which names keycloak.zentrale.svc.cluster.local; through this proxy
(HTTPS_PROXY) it keeps that name while the bytes go to the port-forward. TLS stays end to end, the proxy sees none of it.
With --context CONTEXT, the proxy manages its own read-only kubectl port-forward to service/keycloak and restarts it
automatically whenever Keycloak pods roll out and replace the forwarded pod.
"""
import atexit
import queue
import re
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time

ALLOWED = "keycloak.zentrale.svc.cluster.local:8443"
CONTEXT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]{0,127}$")
BROKEN_FORWARD_HINTS = (
    "lost connection to pod",
    "error forwarding port",
    "error creating error stream",
    "error creating forwarding stream",
    "error copying from",
    "error while proxying",
    "error creating websocket",
    "an error occurred forwarding",
    "error upgrading connection",
    "unable to listen",
)


def pipe(source, sink):
    total = 0
    try:
        while data := source.recv(65536):
            sink.sendall(data)
            total += len(data)
    except OSError:
        pass
    finally:
        for sock, how in ((sink, socket.SHUT_WR), (source, socket.SHUT_RD)):
            try:
                sock.shutdown(how)
            except OSError:
                pass
    return total


class PortForward:
    """Supervises a read-only kubectl port-forward to service/keycloak and restarts it across pod rollouts."""

    def __init__(self, context, *, kubectl="kubectl", namespace="zentrale", service="service/keycloak",
                 remote_port=8443, start_timeout=15.0, stop_event=None):
        self.context = context
        self.kubectl = kubectl
        self.namespace = namespace
        self.service = service
        self.remote_port = remote_port
        self.start_timeout = start_timeout
        self._stop_event = stop_event or threading.Event()
        self._lock = threading.Lock()
        self._proc = None
        self._port = None
        self._stale = False
        self._closed = False
        self._gen = 0

    def _stop_locked(self):
        proc = self._proc
        self._proc = None
        self._port = None
        self._stale = False
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    pass

    def _start_locked(self):
        cmd = [
            self.kubectl,
            f"--context={self.context}",
            "-n",
            self.namespace,
            "port-forward",
            "--address",
            "127.0.0.1",
            self.service,
            f":{self.remote_port}",
        ]
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        found = queue.Queue()
        errors = []
        err_lock = threading.Lock()
        pattern = re.compile(rf"Forwarding from 127\.0\.0\.1:(\d+)\s*->\s*{self.remote_port}\b")

        def drain_stdout():
            try:
                for line in proc.stdout:
                    match = pattern.search(line)
                    if match:
                        found.put(int(match.group(1)))
            except (OSError, ValueError):
                pass
            finally:
                found.put(None)
                try:
                    proc.stdout.close()
                except (OSError, ValueError):
                    pass

        def drain_stderr():
            terminated = False
            try:
                for line in proc.stderr:
                    text = line.strip()
                    if text:
                        with err_lock:
                            if len(errors) < 5:
                                errors.append(text)
                        low = text.lower()
                        if any(hint in low for hint in BROKEN_FORWARD_HINTS):
                            # Trigger reconnect once the forwarded pod goes away during a rollout.
                            with self._lock:
                                if self._proc is proc:
                                    self._stale = True
                            if proc.poll() is None:
                                terminated = True
                                try:
                                    proc.terminate()
                                except OSError:
                                    pass
            except (OSError, ValueError):
                pass
            finally:
                try:
                    proc.stderr.close()
                except (OSError, ValueError):
                    pass
                if terminated and proc.poll() is None:
                    try:
                        proc.wait(timeout=2)
                    except (OSError, subprocess.TimeoutExpired):
                        pass

        threading.Thread(target=drain_stdout, daemon=True).start()
        stderr_thread = threading.Thread(target=drain_stderr, daemon=True)
        stderr_thread.start()

        deadline = time.monotonic() + self.start_timeout
        port = None
        while not self._stop_event.is_set():
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            try:
                item = found.get(timeout=min(0.2, rem))
            except queue.Empty:
                if proc.poll() is not None:
                    break
                continue
            if item is None:
                break
            port = item
            break

        if port is None or proc.poll() is not None or self._stop_event.is_set():
            self._proc = proc
            self._stop_locked()
            stderr_thread.join(timeout=0.2)
            with err_lock:
                detail = "; ".join(errors) if errors else f"exit {proc.returncode}"
            raise OSError(f"kubectl port-forward did not start ({detail})")

        self._proc = proc
        self._port = port
        self._stale = False
        self._gen += 1
        return port, self._gen

    def mark_stale(self, gen):
        proc_to_terminate = None
        with self._lock:
            if self._gen == gen:
                self._stale = True
                if self._proc is not None and self._proc.poll() is None:
                    proc_to_terminate = self._proc
        if proc_to_terminate is not None:
            try:
                proc_to_terminate.terminate()
            except OSError:
                pass

    def open(self, timeout=10):
        last_err = None
        for _ in range(2):
            with self._lock:
                if self._closed or self._stop_event.is_set():
                    raise OSError("proxy closed")
                if self._proc is None or self._proc.poll() is not None or self._stale:
                    self._stop_locked()
                    port, gen = self._start_locked()
                else:
                    port, gen = self._port, self._gen
            try:
                return socket.create_connection(("127.0.0.1", port), timeout=timeout), gen
            except OSError as exc:
                last_err = exc
                self.mark_stale(gen)
        raise last_err

    def connect(self, timeout=10):
        sock, _ = self.open(timeout=timeout)
        return sock

    def close(self):
        self._stop_event.set()
        with self._lock:
            self._closed = True
            self._stop_locked()


def server(target_port=None, *, connector=None, port_forward=None):
    if port_forward is not None:
        def open_upstream():
            return port_forward.open(timeout=10)
    elif connector is not None:
        def open_upstream():
            return connector(), None
    else:
        if target_port is None:
            raise ValueError("either target_port, connector, or port_forward is required")

        def open_upstream():
            return socket.create_connection(("127.0.0.1", target_port), timeout=10), None

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            line = self.rfile.readline(1024)
            if not line:
                return
            request = line.decode("latin-1").split()
            while self.rfile.readline(1024) not in (b"\r\n", b"\n", b""):
                pass
            if len(request) != 3 or request[0] != "CONNECT":
                self.wfile.write(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
                return
            if request[1] != ALLOWED:
                self.wfile.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                return
            try:
                upstream, gen = open_upstream()
            except OSError:
                self.wfile.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                return
            upstream_bytes = [0]

            def forward_back():
                upstream_bytes[0] = pipe(upstream, self.connection)

            with upstream:
                upstream.settimeout(None)
                self.wfile.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                self.wfile.flush()
                back = threading.Thread(target=forward_back, daemon=True)
                back.start()
                pipe(self.connection, upstream)
                back.join()
            # A healthy TLS endpoint always sends ServerHello or an alert; 0 upstream bytes signals a dead port-forward.
            if port_forward is not None and gen is not None and upstream_bytes[0] == 0:
                port_forward.mark_stale(gen)

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True

    return Server(("127.0.0.1", 0), Handler)


def parse_args(argv):
    if len(argv) == 2 and argv[1].isascii() and argv[1].isdigit():
        port = int(argv[1])
        if 1 <= port <= 65535:
            return port, None
        return None, None
    if len(argv) == 3 and argv[1] == "--context" and CONTEXT_RE.fullmatch(argv[2]):
        return None, argv[2]
    if len(argv) == 2 and argv[1].startswith("--context="):
        ctx = argv[1].split("=", 1)[1]
        if CONTEXT_RE.fullmatch(ctx):
            return None, ctx
    return None, None


def main(argv):
    target_port, context = parse_args(argv)
    if target_port is None and context is None:
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    stop_event = threading.Event()
    pf = PortForward(context, stop_event=stop_event) if context is not None else None
    if pf is not None:
        atexit.register(pf.close)
    proxy = server(target_port, port_forward=pf)

    def _stop(_signum, _frame):
        if not stop_event.is_set():
            stop_event.set()
            threading.Thread(target=proxy.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _stop)

    print(proxy.server_address[1], flush=True)
    try:
        proxy.serve_forever()
    finally:
        proxy.server_close()
        if pf is not None:
            pf.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

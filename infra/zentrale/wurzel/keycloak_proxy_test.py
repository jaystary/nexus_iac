#!/usr/bin/env python3
"""The CONNECT proxy lets only Keycloak's Service name through to the port-forward; everything else gets 403."""
import pathlib
import socket
import socketserver
import sys
import tempfile
import textwrap
import threading
import time
import unittest

import keycloak_proxy


class Echo(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.sendall(self.request.recv(1024))


def serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


class Proxy(unittest.TestCase):
    def setUp(self):
        self.echo = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Echo)
        self.proxy = keycloak_proxy.server(serve(self.echo))
        self.port = serve(self.proxy)

    def tearDown(self):
        for server in (self.proxy, self.echo):
            server.shutdown()
            server.server_close()

    def connect(self, target):
        client = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        client.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
        return client, client.recv(1024).decode()

    def test_keycloak_service_is_tunnelled(self):
        client, answer = self.connect(keycloak_proxy.ALLOWED)
        with client:
            self.assertTrue(answer.startswith("HTTP/1.1 200"), answer)
            client.sendall(b"tls bytes")
            self.assertEqual(client.recv(1024), b"tls bytes")

    def test_any_other_target_is_refused(self):
        for target in ("sts.eu-central-1.amazonaws.com:443", "keycloak.zentrale.svc.cluster.local:443", "127.0.0.1:8443"):
            client, answer = self.connect(target)
            with client:
                self.assertTrue(answer.startswith("HTTP/1.1 403"), answer)

    def test_plain_http_is_refused(self):
        client = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        with client:
            client.sendall(b"GET http://keycloak.zentrale.svc.cluster.local:8443/ HTTP/1.1\r\n\r\n")
            self.assertTrue(client.recv(1024).startswith(b"HTTP/1.1 405"))

    def test_empty_disconnect_does_not_fail_handler(self):
        client = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        client.close()
        # Proxy continues serving normally right after an empty disconnect.
        c2, answer = self.connect(keycloak_proxy.ALLOWED)
        with c2:
            self.assertTrue(answer.startswith("HTTP/1.1 200"), answer)

    def test_unreachable_upstream_returns_502(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            dead_port = sock.getsockname()[1]
        proxy = keycloak_proxy.server(dead_port)
        port = serve(proxy)
        try:
            client = socket.create_connection(("127.0.0.1", port), timeout=5)
            with client:
                client.sendall(f"CONNECT {keycloak_proxy.ALLOWED} HTTP/1.1\r\nHost: {keycloak_proxy.ALLOWED}\r\n\r\n".encode())
                self.assertTrue(client.recv(1024).startswith(b"HTTP/1.1 502"))
        finally:
            proxy.shutdown()
            proxy.server_close()

    def test_parse_args_validates_port_and_context(self):
        self.assertEqual(keycloak_proxy.parse_args(["keycloak_proxy.py", "18443"]), (18443, None))
        self.assertEqual(keycloak_proxy.parse_args(["keycloak_proxy.py", "--context", "nordwind"]), (None, "nordwind"))
        self.assertEqual(keycloak_proxy.parse_args(["keycloak_proxy.py", "--context=nordwind"]), (None, "nordwind"))
        for bad in (
            ["keycloak_proxy.py"],
            ["keycloak_proxy.py", "0"],
            ["keycloak_proxy.py", "70000"],
            ["keycloak_proxy.py", "\u0661\u0668\u0664\u0664\u0663"],
            ["keycloak_proxy.py", "--context", "-bad"],
            ["keycloak_proxy.py", "--context", "bad context"],
            ["keycloak_proxy.py", "--context"],
        ):
            self.assertEqual(keycloak_proxy.parse_args(bad), (None, None), bad)

    def test_context_mode_restarts_port_forward_after_pod_rollout(self):
        with tempfile.TemporaryDirectory() as tmp:
            count_file = pathlib.Path(tmp) / "starts"
            fake_kubectl = pathlib.Path(tmp) / "kubectl"
            fake_kubectl.write_text(
                f"#!{sys.executable}\n"
                + textwrap.dedent(
                    f"""\
                    import pathlib, signal, socketserver, sys
                    assert sys.argv[1:] == ["--context=nordwind", "-n", "zentrale", "port-forward", "--address", "127.0.0.1", "service/keycloak", ":8443"], sys.argv
                    cf = pathlib.Path({str(count_file)!r})
                    n = int(cf.read_text()) + 1 if cf.exists() else 1
                    cf.write_text(str(n))

                    class Handler(socketserver.BaseRequestHandler):
                        def handle(self):
                            data = self.request.recv(1024)
                            self.request.sendall(f"gen{{n}}:".encode() + data)

                    srv = socketserver.TCPServer(("127.0.0.1", 0), Handler)
                    port = srv.server_address[1]
                    print(f"Forwarding from 127.0.0.1:{{port}} -> 8443", flush=True)
                    if n == 1:
                        # Serve one connection, then simulate pod termination dropping port-forward.
                        srv.handle_request()
                        print("E1125 lost connection to pod", file=sys.stderr, flush=True)
                        srv.server_close()
                        sys.exit(1)
                    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
                    srv.serve_forever()
                    """
                ),
                encoding="utf-8",
            )
            fake_kubectl.chmod(0o755)
            pf = keycloak_proxy.PortForward("nordwind", kubectl=str(fake_kubectl), start_timeout=5.0)
            proxy = keycloak_proxy.server(port_forward=pf)
            port = serve(proxy)
            try:
                # Disallowed targets return 403 without even invoking kubectl.
                client = socket.create_connection(("127.0.0.1", port), timeout=5)
                with client:
                    client.sendall(b"CONNECT sts.eu-central-1.amazonaws.com:443 HTTP/1.1\r\n\r\n")
                    self.assertTrue(client.recv(1024).startswith(b"HTTP/1.1 403"))
                self.assertFalse(count_file.exists())

                # First allowed connection hits generation 1, which then drops like a replaced pod.
                c1 = socket.create_connection(("127.0.0.1", port), timeout=5)
                with c1:
                    c1.sendall(f"CONNECT {keycloak_proxy.ALLOWED} HTTP/1.1\r\nHost: {keycloak_proxy.ALLOWED}\r\n\r\n".encode())
                    self.assertTrue(c1.recv(1024).startswith(b"HTTP/1.1 200"))
                    c1.sendall(b"first")
                    self.assertEqual(c1.recv(1024), b"gen1:first")

                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and pf._proc is not None and pf._proc.poll() is None:
                    time.sleep(0.05)

                c2 = socket.create_connection(("127.0.0.1", port), timeout=5)
                with c2:
                    c2.sendall(f"CONNECT {keycloak_proxy.ALLOWED} HTTP/1.1\r\nHost: {keycloak_proxy.ALLOWED}\r\n\r\n".encode())
                    self.assertTrue(c2.recv(1024).startswith(b"HTTP/1.1 200"))
                    c2.sendall(b"second")
                    self.assertEqual(c2.recv(1024), b"gen2:second")
                self.assertEqual(int(count_file.read_text()), 2)
            finally:
                proxy.shutdown()
                proxy.server_close()
                pf.close()

    def test_context_mode_restarts_when_still_alive_kubectl_returns_zero_byte_eof(self):
        # Simulates a stale kubectl port-forward that stays alive without printing a known stderr error,
        # accepts TCP, and immediately closes with 0 bytes (dead target pod behind SSM/WebSocket tunnel).
        with tempfile.TemporaryDirectory() as tmp:
            count_file = pathlib.Path(tmp) / "starts"
            fake_kubectl = pathlib.Path(tmp) / "kubectl"
            fake_kubectl.write_text(
                f"#!{sys.executable}\n"
                + textwrap.dedent(
                    f"""\
                    import pathlib, signal, socketserver, sys
                    cf = pathlib.Path({str(count_file)!r})
                    n = int(cf.read_text()) + 1 if cf.exists() else 1
                    cf.write_text(str(n))

                    class Handler(socketserver.BaseRequestHandler):
                        def handle(self):
                            data = self.request.recv(1024)
                            if n == 1:
                                # Close immediately with 0 bytes while keeping kubectl alive.
                                return
                            self.request.sendall(f"gen{{n}}:".encode() + data)

                    srv = socketserver.TCPServer(("127.0.0.1", 0), Handler)
                    port = srv.server_address[1]
                    print(f"Forwarding from 127.0.0.1:{{port}} -> 8443", flush=True)
                    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
                    srv.serve_forever()
                    """
                ),
                encoding="utf-8",
            )
            fake_kubectl.chmod(0o755)
            pf = keycloak_proxy.PortForward("nordwind", kubectl=str(fake_kubectl), start_timeout=5.0)
            proxy = keycloak_proxy.server(port_forward=pf)
            port = serve(proxy)
            try:
                c1 = socket.create_connection(("127.0.0.1", port), timeout=5)
                with c1:
                    c1.sendall(f"CONNECT {keycloak_proxy.ALLOWED} HTTP/1.1\r\nHost: {keycloak_proxy.ALLOWED}\r\n\r\n".encode())
                    self.assertTrue(c1.recv(1024).startswith(b"HTTP/1.1 200"))
                    c1.sendall(b"client-hello")
                    self.assertEqual(c1.recv(1024), b"")

                # Wait briefly for proxy handler to mark gen 1 stale after observing 0 upstream bytes.
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and not pf._stale:
                    time.sleep(0.05)
                self.assertTrue(pf._stale)

                c2 = socket.create_connection(("127.0.0.1", port), timeout=5)
                with c2:
                    c2.sendall(f"CONNECT {keycloak_proxy.ALLOWED} HTTP/1.1\r\nHost: {keycloak_proxy.ALLOWED}\r\n\r\n".encode())
                    self.assertTrue(c2.recv(1024).startswith(b"HTTP/1.1 200"))
                    c2.sendall(b"retry")
                    self.assertEqual(c2.recv(1024), b"gen2:retry")
                self.assertEqual(int(count_file.read_text()), 2)
            finally:
                proxy.shutdown()
                proxy.server_close()
                pf.close()


if __name__ == "__main__":
    unittest.main()

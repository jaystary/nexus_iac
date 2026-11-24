#!/usr/bin/env python3
"""CONNECT proxy on 127.0.0.1 that lets only Keycloak's Service name through to a local kubectl port-forward.

usage: keycloak_proxy.py TARGET_PORT   (prints the port it listens on, then serves until killed)

The Keycloak provider verifies the server certificate, which names keycloak.zentrale.svc.cluster.local; through this proxy
(HTTPS_PROXY) it keeps that name while the bytes go to the port-forward. TLS stays end to end, the proxy sees none of it.
"""
import socket
import socketserver
import sys
import threading

ALLOWED = "keycloak.zentrale.svc.cluster.local:8443"


def pipe(source, sink):
    try:
        while data := source.recv(65536):
            sink.sendall(data)
    except OSError:
        pass
    finally:
        sink.close()


def server(target_port):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            request = self.rfile.readline(1024).decode("latin-1").split()
            while self.rfile.readline(1024) not in (b"\r\n", b"\n", b""):
                pass
            if len(request) != 3 or request[0] != "CONNECT":
                self.wfile.write(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
                return
            if request[1] != ALLOWED:
                self.wfile.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                return
            upstream = socket.create_connection(("127.0.0.1", target_port), timeout=10)
            upstream.settimeout(None)
            self.wfile.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            self.wfile.flush()
            back = threading.Thread(target=pipe, args=(upstream, self.connection), daemon=True)
            back.start()
            pipe(self.connection, upstream)
            back.join()

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True

    return Server(("127.0.0.1", 0), Handler)


def main(argv):
    if len(argv) != 2 or not argv[1].isdigit():
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    proxy = server(int(argv[1]))
    print(proxy.server_address[1], flush=True)
    proxy.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

#!/usr/bin/env python3
"""The CONNECT proxy lets only Keycloak's Service name through to the port-forward; everything else gets 403."""
import socket
import socketserver
import threading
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


if __name__ == "__main__":
    unittest.main()

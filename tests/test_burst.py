# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Ráfagas de conexiones (0.48.2): el servidor atiende decenas de clientes a la vez sin perder ni resetear ninguno."""
import http.client
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from dllm.util import FastHTTPServer  # noqa: E402


class Lento(BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(0.2)
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class Rafaga(unittest.TestCase):
    def test_cien_conexiones_a_la_vez(self):
        srv = FastHTTPServer(("127.0.0.1", 0), Lento)
        self.assertGreaterEqual(srv.request_queue_size, 128)   # con la cola por defecto (5) se perdían un tercio
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port, ok, bad = srv.server_address[1], [], []

        def go():
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
                c.request("GET", "/")
                r = c.getresponse()
                r.read()
                ok.append(r.status)
            except OSError as e:
                bad.append(e)
        th = [threading.Thread(target=go) for _ in range(100)]
        [t.start() for t in th]
        [t.join() for t in th]
        srv.shutdown()
        srv.server_close()
        self.assertEqual((len(ok), len(bad)), (100, 0), bad[:2])


if __name__ == "__main__":
    unittest.main()

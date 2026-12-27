# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 dasehe and DLLM contributors
"""A port with connections still closing is free; a port somebody listens on is not."""
import os
import socket
import unittest

from dllm import util


@unittest.skipIf(os.name == "nt", "Windows uses exclusive ports")
class TimeWait(unittest.TestCase):
    def test_closing_connections_do_not_block_a_port(self):
        s = socket.socket()
        util.listen_socket_opts(s)      # as every DLLM server listens
        s.bind(("", 0))
        s.listen()
        port = s.getsockname()[1]
        self.assertFalse(util.port_free(port))
        c = socket.create_connection(("127.0.0.1", port))
        conn, _ = s.accept()
        conn.close()          # the side that closes first keeps the TIME_WAIT
        c.recv(1)
        c.close()
        s.close()
        self.assertTrue(util.port_free(port))


if __name__ == "__main__":
    unittest.main()

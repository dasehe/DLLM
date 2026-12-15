# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Installer ports: a busy default moves to the next free port, a busy port chosen by the administrator is refused, and the
result announces the LAN address."""
import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import util, wizard  # noqa: E402


class Ports(unittest.TestCase):
    def busy(self, *ports):
        return mock.patch.object(util, "port_free", lambda p, udp=False: p not in ports)

    def test_free_ports_are_kept(self):
        with self.busy(), mock.patch.object(wizard, "_own_ports", lambda: set()):
            rows = wizard.plan_ports({}, "both")
        self.assertEqual([(k, p, n) for k, _l, p, n in rows], [("api_port", 8080, ""), ("agent_port", 8765, ""), ("rpc_port", 50051, "")])

    def test_busy_default_moves_to_the_next_free_port_and_says_so(self):
        with self.busy(8080, 8081), mock.patch.object(wizard, "_own_ports", lambda: set()):
            rows = wizard.plan_ports({}, "orchestrator")
        self.assertEqual(rows[0][2], 8082)
        self.assertIn("8080 is in use by another program: using 8082", rows[0][3])

    def test_busy_port_chosen_by_the_administrator_is_refused(self):
        with self.busy(9000), mock.patch.object(wizard, "_own_ports", lambda: set()):
            with self.assertRaises(ValueError) as e:
                wizard.plan_ports({"api_port": 9000}, "orchestrator")
        self.assertIn("already in use", str(e.exception))

    def test_ports_of_this_installation_are_not_busy(self):
        with self.busy(8080), mock.patch.object(wizard, "_own_ports", lambda: {8080}):
            self.assertEqual(wizard.plan_ports({"api_port": 8080}, "orchestrator")[0][2], 8080)

    def test_reinstalling_keeps_the_ports_already_installed(self):
        with self.busy(8080, 8081), mock.patch.object(wizard, "_current_ports", lambda: {"api_port": 8081, "agent_port": 8765}):
            rows = wizard.plan_ports({}, "both")
        self.assertEqual({k: p for k, _l, p, _n in rows}["api_port"], 8081)
        self.assertEqual([n for *_x, n in rows], ["", "", ""])

    def test_only_the_ports_of_the_role_are_planned(self):
        with self.busy(), mock.patch.object(wizard, "_own_ports", lambda: set()):
            self.assertEqual([r[0] for r in wizard.plan_ports({}, "node")], ["agent_port", "rpc_port"])
            self.assertEqual([r[0] for r in wizard.plan_ports({}, "orchestrator")], ["api_port"])

    def test_next_free_port_skips_the_busy_and_the_taken(self):
        with self.busy(7000, 7001):
            self.assertEqual(util.next_free_port(7000, taken={7002}), 7003)

    def test_real_socket_is_detected_as_busy(self):
        import socket
        s = socket.socket()
        s.bind(("", 0))
        s.listen(1)
        try:
            self.assertFalse(util.port_free(s.getsockname()[1]))
        finally:
            s.close()

    def test_the_result_announces_the_lan_address(self):
        r = {"role": "both", "ui_url": "http://127.0.0.1:8080", "lan_ip": "192.168.1.9", "api_port": 8080, "exposed": True,
             "api_key": "k", "join_code": "DLLM1-x", "agent_port": 8765, "rpc_port": 50051, "autostart": True,
             "firewall": [], "port_notes": ["panel/API port 8080 is in use by another program: using 8081"]}
        out = io.StringIO()
        with redirect_stdout(out):
            wizard._print_result(r)
        txt = out.getvalue()
        self.assertIn("On your network: http://192.168.1.9:8080", txt)
        self.assertIn("Node agent on your network: 192.168.1.9:8765", txt)
        self.assertIn("using 8081", txt)
        r["exposed"] = False
        out = io.StringIO()
        with redirect_stdout(out):
            wizard._print_result(r)
        self.assertIn("Only reachable from this computer", out.getvalue())


if __name__ == "__main__":
    unittest.main()

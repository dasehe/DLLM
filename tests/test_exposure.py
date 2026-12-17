# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Where the panel and API listen (`dllm expose`, Settings → Network access): modes, validation, the API key, the rules of the route."""
import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from dllm import cli, config, exposure  # noqa: E402

IP_OUT = """1: lo    inet 127.0.0.1/8 scope host lo
2: eth0    inet 192.168.1.50/24 brd 192.168.1.255 scope global eth0
3: wg0    inet 10.8.0.2/24 scope global wg0
4: eth1    inet 169.254.7.7/16 scope link eth1
"""
ADDRS = [{"ip": "192.168.1.50", "iface": "eth0"}, {"ip": "10.8.0.2", "iface": "wg0"}]


def conf(host="127.0.0.1", key=None, role="orchestrator"):
    return {"version": 1, "role": role, "secret": "s", "orchestrator": {"host": host, "port": 8080, "api_key": key}}


class Modes(unittest.TestCase):
    def test_a_host_is_local_lan_or_one_address(self):
        self.assertEqual([exposure.mode_of(h) for h in ("127.0.0.1", "localhost", "::1", "0.0.0.0", "::", "", "192.168.1.50")],
                         ["local", "local", "local", "lan", "lan", "lan", "ip"])

    def test_addresses_skip_loopback_and_link_local_and_put_the_lan_one_first(self):
        with mock.patch.object(config, "lan_ip", return_value="192.168.1.50"):
            a = exposure.addresses(run=lambda cmd: IP_OUT)
        self.assertEqual(a, ADDRS)

    def test_addresses_on_windows_come_from_powershell(self):
        with mock.patch.object(config, "lan_ip", return_value="192.168.1.50"), mock.patch.object(exposure, "os", types.SimpleNamespace(name="nt")):
            a = exposure.addresses(run=lambda cmd: "Ethernet|192.168.1.50\nWireGuard|10.8.0.2\n")
        self.assertEqual(a, [{"ip": "192.168.1.50", "iface": "Ethernet"}, {"ip": "10.8.0.2", "iface": "WireGuard"}])

    def test_a_failing_command_still_offers_the_lan_address(self):
        def boom(cmd):
            raise OSError("no ip command")
        with mock.patch.object(config, "lan_ip", return_value="192.168.1.50"):
            self.assertEqual(exposure.addresses(run=boom), [{"ip": "192.168.1.50", "iface": ""}])


class Validate(unittest.TestCase):
    def test_the_three_choices(self):
        self.assertEqual(exposure.validate("local"), "127.0.0.1")
        self.assertEqual(exposure.validate("lan"), "0.0.0.0")
        self.assertEqual(exposure.validate("ip", "10.8.0.2", ADDRS), "10.8.0.2")

    def test_bad_choices_say_why(self):
        for mode, ip, text in (("nope", None, "choose"), ("ip", "", "IPv4"), ("ip", "300.1.1.1", "IPv4"), ("ip", "a.b.c.d", "IPv4"),
                               ("ip", "127.0.0.2", "this computer only"), ("ip", "203.0.113.9", "not an address of this computer")):
            with self.assertRaises(ValueError) as cm:
                exposure.validate(mode, ip, ADDRS)
            self.assertIn(text, str(cm.exception), (mode, ip))


class Apply(unittest.TestCase):
    def test_leaving_this_computer_creates_an_api_key_once(self):
        c = conf()
        r = exposure.apply(c, "lan")
        self.assertEqual((r["host"], r["mode"], r["key_created"]), ("0.0.0.0", "lan", True))
        key = c["orchestrator"]["api_key"]
        self.assertEqual(len(key), 24)
        r = exposure.apply(c, "ip", "192.168.1.50", ADDRS)
        self.assertFalse(r["key_created"])
        self.assertEqual(c["orchestrator"]["api_key"], key)          # the key is kept, not renewed

    def test_going_back_to_this_computer_keeps_the_key_and_needs_none(self):
        c = conf("0.0.0.0", "k" * 24)
        self.assertEqual(exposure.apply(c, "local")["host"], "127.0.0.1")
        self.assertEqual(c["orchestrator"]["api_key"], "k" * 24)

    def test_url_points_at_the_lan_address_when_it_listens_everywhere(self):
        with mock.patch.object(config, "lan_ip", return_value="192.168.1.50"):
            self.assertEqual(exposure.url_for("0.0.0.0", 8080), "http://192.168.1.50:8080/")
            self.assertEqual(exposure.url_for("10.8.0.2", 9000, tls=True), "https://10.8.0.2:9000/")


class Decide(unittest.TestCase):
    """The rules of POST /api/system/exposure."""

    def test_the_first_exposure_from_this_computer_creates_the_key_and_asks_for_a_restart(self):
        c = conf()
        st, out = exposure.decide(c, "127.0.0.1", True, False, {"mode": "lan"}, ADDRS)
        self.assertEqual(st, 200)
        self.assertTrue(out["changed"] and out["restarting"] and out["key_created"])
        self.assertEqual(out["api_key"], c["orchestrator"]["api_key"])
        self.assertEqual(c["orchestrator"]["host"], "0.0.0.0")

    def test_the_same_choice_changes_nothing(self):
        c = conf("0.0.0.0", "k" * 24)
        st, out = exposure.decide(c, "0.0.0.0", False, False, {"mode": "lan"}, ADDRS)
        self.assertEqual((st, out["changed"]), (200, False))
        self.assertNotIn("restarting", out)

    def test_it_applies_when_the_saved_value_was_not_yet_running(self):
        c = conf("0.0.0.0", "k" * 24)     # saved but the process still listens on the old address
        st, out = exposure.decide(c, "127.0.0.1", True, False, {"mode": "lan"}, ADDRS)
        self.assertEqual((st, out["changed"]), (200, True))

    def test_without_config_json_it_cannot_be_saved(self):
        st, out = exposure.decide({}, "127.0.0.1", True, False, {"mode": "lan"}, ADDRS)
        self.assertEqual(st, 400)
        self.assertIn("started by hand", out["error"])

    def test_a_bad_address_is_a_400(self):
        st, out = exposure.decide(conf(), "127.0.0.1", True, False, {"mode": "ip", "ip": "203.0.113.9"}, ADDRS)
        self.assertEqual(st, 400)
        self.assertIn("not an address", out["error"])

    def test_a_high_availability_member_cannot_go_back_to_local(self):
        c = conf("0.0.0.0", "k" * 24)
        st, out = exposure.decide(c, "0.0.0.0", True, True, {"mode": "local"}, ADDRS)
        self.assertEqual(st, 409)
        self.assertEqual(c["orchestrator"]["host"], "0.0.0.0")       # nothing was written
        st, out = exposure.decide(c, "0.0.0.0", True, True, {"mode": "ip", "ip": "192.168.1.50"}, ADDRS)   # other addresses are fine
        self.assertEqual(st, 200)

    def test_limiting_to_local_over_the_network_needs_confirmation(self):
        c = conf("0.0.0.0", "k" * 24)
        st, out = exposure.decide(c, "0.0.0.0", False, False, {"mode": "local"}, ADDRS)
        self.assertEqual((st, out.get("needs_confirm")), (400, True))
        self.assertEqual(c["orchestrator"]["host"], "0.0.0.0")
        st, out = exposure.decide(c, "0.0.0.0", False, False, {"mode": "local", "confirm": True}, ADDRS)
        self.assertEqual((st, out["changed"]), (200, True))
        self.assertEqual(c["orchestrator"]["host"], "127.0.0.1")
        st, out = exposure.decide(conf("0.0.0.0", "k"), "0.0.0.0", True, False, {"mode": "local"}, ADDRS)   # from this computer: no question
        self.assertEqual(st, 200)


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"DLLM_HOME": self.tmp})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(config, "lan_ip", return_value="192.168.1.50"), \
                mock.patch.object(exposure, "addresses", return_value=ADDRS), mock.patch.object(sys, "argv", ["dllm", "expose", *argv]):
            try:
                cli.main()
                code = 0
            except SystemExit as e:
                code = e.code or 0
                if isinstance(code, str):
                    out.write(code)
                    code = 1
        return code, out.getvalue()

    def test_status_says_where_it_listens_and_how_to_change_it(self):
        config.save(conf())
        code, text = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("only this computer", text)
        self.assertIn("dllm expose network", text)
        config.save(conf("0.0.0.0", "k" * 24))
        self.assertIn("http://192.168.1.50:8080/", self.run_cli("status")[1])

    def test_a_node_has_no_panel_to_expose(self):
        config.save(conf(role="node"))
        code, text = self.run_cli("network")
        self.assertEqual(code, 1)
        self.assertIn("does not run the orchestrator", text)

    def test_when_dllm_is_not_running_it_writes_the_config_and_says_it_applies_on_the_next_start(self):
        config.save(dict(conf(), orchestrator=dict(conf()["orchestrator"], port=1)))   # port 1: nothing listens there
        code, text = self.run_cli("network")
        self.assertEqual(code, 0)
        self.assertIn("next time it starts", text)
        self.assertIn("API key created", text)
        saved = config.load()["orchestrator"]
        self.assertEqual(saved["host"], "0.0.0.0")
        self.assertEqual(len(saved["api_key"]), 24)
        code, text = self.run_cli("--ip", "192.168.1.50")
        self.assertEqual(config.load()["orchestrator"]["host"], "192.168.1.50")
        self.assertNotIn("API key created", text)                                         # the key already existed
        code, text = self.run_cli("--ip", "203.0.113.9")
        self.assertEqual(code, 1)
        self.assertIn("not an address", text)
        self.assertEqual(config.load()["orchestrator"]["host"], "192.168.1.50")           # unchanged by the failed attempt


    def test_it_asks_the_address_where_dllm_really_listens(self):
        c = conf("192.168.1.50", "k" * 24)
        config.save(c)
        probed, called = [], []
        sock = mock.MagicMock()

        def connect(addr, timeout=None):
            probed.append(addr)
            return sock

        def api(args, method, path, body=None):
            called.append((args.url, method, path, body))
            return {"ok": True, "changed": True, "mode": "local", "host": "127.0.0.1", "url": "http://127.0.0.1:8080/"}
        with mock.patch.object(cli.socket, "create_connection", side_effect=connect), mock.patch.object(cli, "_api", side_effect=api):
            code, text = self.run_cli("local")
        self.assertEqual(code, 0)
        self.assertEqual(probed, [("192.168.1.50", 8080)])             # loopback does not answer when it listens on one address
        self.assertEqual(called[0][:3], ("http://192.168.1.50:8080", "POST", "/api/system/exposure"))
        self.assertEqual(called[0][3]["mode"], "local")
        self.assertIn("this computer only", text)
        self.assertEqual(config.load()["orchestrator"]["host"], "192.168.1.50")   # the running orchestrator writes it, not the command

    def test_with_https_it_saves_and_asks_to_restart_instead_of_calling_the_api(self):
        c = conf()
        c["orchestrator"]["tls"] = {"mode": "self-signed"}
        config.save(c)
        with mock.patch.object(cli.socket, "create_connection", return_value=mock.MagicMock()), mock.patch.object(cli, "_api") as api:
            code, text = self.run_cli("network")
        api.assert_not_called()
        self.assertIn("running with HTTPS", text)
        self.assertEqual(config.load()["orchestrator"]["host"], "0.0.0.0")


if __name__ == "__main__":
    unittest.main()

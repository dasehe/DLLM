# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""0.49.x: floating cluster IP (validation, assignment, Linux helper, and who holds it according to the role)."""
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import config, ha, ha_admin, vip  # noqa: E402
from dllm.orch_base import Registry  # noqa: E402

HELPER = Path(__file__).resolve().parent.parent / "dllm" / "vip_helper.sh"
SECRET = "test-secret-123456789012345"


class WindowsDhcp(unittest.TestCase):
    """Found in the real lab: on a DHCP card New-NetIPAddress switched DHCP off and the Windows orchestrator lost its own address."""

    def run_up(self, dhcp_out, rc=0):
        calls = []

        def fake(cmd, timeout=20):
            text = cmd[-1] if isinstance(cmd, list) else str(cmd)
            calls.append(text)
            if "Get-NetIPInterface" in text:
                return rc, dhcp_out
            return 0, ""
        with mock.patch.dict(os.environ, {"DLLM_VIP_DRYRUN": "0"}), mock.patch.object(vip, "_osn", return_value="windows"), \
                mock.patch.object(vip, "_run", side_effect=fake), mock.patch.object(vip, "present", return_value=False):
            return vip.up("192.168.1.250", 24, "Ethernet"), calls

    def test_a_dhcp_card_is_not_touched(self):
        (ok, why), calls = self.run_up("Enabled")
        self.assertFalse(ok)
        self.assertIn("DHCP", why)
        self.assertFalse(any("New-NetIPAddress" in c for c in calls))

    def test_a_fixed_ip_card_gets_the_floating_ip(self):
        (ok, _), calls = self.run_up("Disabled")
        self.assertTrue(ok)
        self.assertTrue(any("New-NetIPAddress" in c for c in calls))

    def test_if_it_cannot_be_checked_nothing_is_changed(self):
        (ok, _), calls = self.run_up("error", rc=1)
        self.assertFalse(ok)
        self.assertFalse(any("New-NetIPAddress" in c for c in calls))


class Validation(unittest.TestCase):
    def test_the_ip_must_be_on_the_same_network_and_not_reserved(self):
        self.assertEqual(vip.validate("192.168.1.200", "192.168.1.10", 24), "192.168.1.200")
        for bad, msg in (("hello", "IPv4"), ("192.168.2.5", "same network"), ("192.168.1.0", "broadcast"), ("192.168.1.255", "broadcast")):
            with self.assertRaises(ValueError) as e:
                vip.validate(bad, "192.168.1.10", 24)
            self.assertIn(msg, str(e.exception))
        with self.assertRaises(ValueError):
            vip.validate("192.168.1.20", "192.168.1.10", 24, taken={"192.168.1.20"})              # already used by an orchestrator or a node

    def test_assigns_the_first_free_one_starting_from_the_end(self):
        usados = {"192.168.1.254", "192.168.1.253"}
        with mock.patch.object(vip, "in_use", side_effect=lambda ip, timeout=1.0: ip in usados):
            self.assertEqual(vip.suggest("192.168.1.10", 24), "192.168.1.252")
        with mock.patch.object(vip, "in_use", return_value=True):
            self.assertIsNone(vip.suggest("192.168.1.10", 24))                                    # no free slot
        with mock.patch.object(vip, "in_use", return_value=False):
            self.assertEqual(vip.suggest("192.168.1.10", 24, taken={"192.168.1.254"}), "192.168.1.253")


class Simulated(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        e = mock.patch.dict(os.environ, {"DLLM_VIP_DRYRUN": "1"})
        e.start()
        self.addCleanup(e.stop)

    def test_set_and_remove_without_touching_the_network(self):
        self.assertFalse(vip.present("192.168.1.200"))
        self.assertEqual(vip.up("192.168.1.200", 24, "eth0")[0], True)
        self.assertTrue(vip.present("192.168.1.200"))
        self.assertTrue(vip.down("192.168.1.200")[0])
        self.assertFalse(vip.present("192.168.1.200"))


class Role(unittest.TestCase):
    """The active one holds it; if it steps aside, goes blind or stops, it releases it; a standby does not hold it."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        e = mock.patch.dict(os.environ, {"DLLM_VIP_DRYRUN": "1"})
        e.start()
        self.addCleanup(e.stop)
        for q in (mock.patch.object(config, "lan_ip", return_value="192.168.1.10"),        # the machine's own network must not matter:
                  mock.patch.object(vip, "iface_of", return_value=("eth0", 24))):          # the GitHub runner is on 10.0.128.0/20
            q.start()
            self.addCleanup(q.stop)
        config.save({"version": "x", "role": "orchestrator", "secret": SECRET})
        c = dict(ha.DEFAULTS, **ha.new_identity("A", 1, "http://192.168.1.10:8080"))
        c["vip"] = {"ip": "192.168.1.200", "off": False}
        c["peers"] = [{"id": "b", "name": "B", "url": "http://192.168.1.11:8080", "host": "192.168.1.11", "port": 8080, "beacon_port": 50999, "priority": 2}]
        ha.save_conf(c)
        self.act = ha.HAActive(types.SimpleNamespace(shutdown=mock.Mock(), inventory=lambda: [], event=lambda *a, **k: None), Registry(SECRET), SECRET)
        self.act.c = c

    def test_the_active_one_sets_it_and_releases_it_when_stepping_aside(self):
        self.act.ensure_vip()
        self.assertTrue(vip.present("192.168.1.200"))
        self.assertTrue(self.act.vip_state["present"])
        self.act.stopping = True                                                     # planned handover, stop or fencing
        self.act.ensure_vip()
        self.assertFalse(vip.present("192.168.1.200"))

    def test_if_blind_it_does_not_hold_it(self):
        self.act.ensure_vip()
        self.act.blind_ticks = 2                                                     # reaches no node outside the cluster
        self.assertTrue(self.act.degraded())
        self.act.ensure_vip()
        self.assertFalse(vip.present("192.168.1.200"))
        self.assertTrue(self.act.status()["degraded"])

    def test_in_maintenance_it_does_not_hold_it(self):
        self.act.c["maintenance"] = True
        self.act.ensure_vip()
        self.assertFalse(vip.present("192.168.1.200"))

    def test_if_another_machine_answers_it_waits_and_does_not_override(self):
        with mock.patch.object(vip, "in_use", return_value=True):
            self.act.ensure_vip()
        self.assertFalse(vip.present("192.168.1.200"))
        self.assertTrue(self.act.vip_state["waiting"])
        self.act.ensure_vip()                                                        # it already released it
        self.assertTrue(vip.present("192.168.1.200"))

    def test_change_the_ip_manual_automatic_or_remove_it(self):
        self.act.ensure_vip()
        new = self.act.set_vip("192.168.1.201")
        self.assertEqual(new["ip"], "192.168.1.201")
        self.assertFalse(vip.present("192.168.1.200"))                               # the old one is released
        self.assertTrue(vip.present("192.168.1.201"))
        self.assertGreater(ha.conf()["gen"], 0)                                      # and all members will know it (versioned list)
        self.assertEqual(ha.conf()["vip"]["ip"], "192.168.1.201")
        with self.assertRaises(ValueError):
            self.act.set_vip("192.168.1.11")                                        # it is another orchestrator's
        with self.assertRaises(ValueError):
            self.act.set_vip("10.9.9.9")                                            # another network
        self.assertEqual(self.act.set_vip("off")["off"], True)
        self.assertFalse(vip.present("192.168.1.201"))
        with mock.patch.object(vip, "suggest", return_value="192.168.1.250"):
            self.assertEqual(self.act.set_vip("auto")["ip"], "192.168.1.250")

    def test_standbys_know_the_ip_and_do_not_hold_it(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://192.168.1.11:8080"))
        c["peers"] = [{"id": "a", "name": "A", "url": "http://192.168.1.10:8080", "host": "192.168.1.10", "port": 8080, "beacon_port": 50999, "priority": 1}]
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        st.merge_group([c["peers"][0], ha.member(c)], gen=3, vip={"ip": "192.168.1.200", "off": False})
        self.assertEqual(ha.conf()["vip"]["ip"], "192.168.1.200")                  # everyone knows it
        vip.up("192.168.1.200")                                                      # (left over from a previous active node)
        st.drop_stale_vip(time.time())
        self.assertFalse(vip.present("192.168.1.200"))

    def test_creating_the_cluster_assigns_one_unless_another_is_given(self):
        ha.save_conf(dict(ha.DEFAULTS))
        with mock.patch.object(vip, "suggest", return_value="192.168.1.250"):
            c = ha_admin.create("Casa", "A", "http://192.168.1.10:8080")
        self.assertEqual(c["vip"]["ip"], "192.168.1.250")
        ha.save_conf(dict(ha.DEFAULTS))
        with mock.patch.object(vip, "network_of", return_value=__import__("ipaddress").ip_network("192.168.1.0/24")):
            c = ha_admin.create("Casa", "A", "http://192.168.1.10:8080", vip_ip="192.168.1.205")
        self.assertEqual(c["vip"]["ip"], "192.168.1.205")                          # the one the user asks for
        ha.save_conf(dict(ha.DEFAULTS))
        with mock.patch.object(vip, "network_of", return_value=__import__("ipaddress").ip_network("192.168.1.0/24")):
            with self.assertRaises(ValueError):
                ha_admin.create("Casa", "A", "http://192.168.1.10:8080", vip_ip="172.16.0.5")


@unittest.skipIf(os.name == "nt", "Linux helper")
class Helper(unittest.TestCase):
    """The helper (which will run as root) rejects anything that is not a reasonable IPv4 and a real interface, without ever touching the network."""

    def run_helper(self, *args):
        r = subprocess.run(["sh", str(HELPER)] + list(args), capture_output=True, text=True)
        return r.returncode, r.stderr

    def test_rejects_bad_arguments(self):
        for args in ((), ("add", "1.2.3.4/24"), ("add", "999.1.1.1/24", "lo"), ("add", "127.0.0.1/8", "lo"), ("add", "224.0.0.1/24", "lo"),
                     ("add", "192.168.1.200/99", "lo"), ("add", "192.168.1.200/24", "../etc"), ("add", "192.168.1.200/24", "no-existe0"),
                     ("add", "192.168.1.200; rm -rf /", "lo"), ("add", "192.168.1.200/24", "lo", "1"), ("add", "192.168.1.200/24", "lo", "999"), ("add", "192.168.1.200/24", "lo", "x"), ("borrar", "192.168.1.200/24", "lo"), ("add", "192.168.1.200", "lo")):
            code, err = self.run_helper(*args)
            self.assertEqual(code, 2, (args, err))

    def test_the_expiry_reaches_the_helper_as_the_last_argument(self):
        with mock.patch.object(vip.os, "geteuid", return_value=1000), mock.patch.object(vip, "helper_installed", return_value=True), \
                mock.patch.object(vip, "_run", return_value=(0, "")) as run, mock.patch.object(vip, "_osn", return_value="linux"), \
                mock.patch.object(vip, "dry", return_value=False):
            vip.up("192.168.1.200", 24, "eth0", ttl=12)
        self.assertEqual(run.call_args[0][0], ["sudo", "-n", vip.HELPER, "add", "192.168.1.200/24", "eth0", "12"])

    def test_the_prefix_is_extracted_correctly_from_ip_output(self):
        """Regression: a greedy sed returned “2:24” when removing the IP (seen on a real VM)."""
        src = HELPER.read_text()
        awk = src[src.index("awk -v ip=\"$ip\" '") + len("awk -v ip=\"$ip\" '"):]
        awk = awk[:awk.index("'")]
        out = ("2: ens18    inet 192.168.1.250/24 brd 192.168.1.255 scope global secondary ens18:dllm\\       valid_lft 9sec preferred_lft 9sec\n"
               "2: ens18    inet 192.168.1.152/16 brd 192.168.1.255 scope global ens18\\       valid_lft forever preferred_lft forever\n")
        for ip, pre in (("192.168.1.250", "24"), ("192.168.1.152", "16"), ("192.168.1.9", "")):
            r = subprocess.run(["awk", "-v", f"ip={ip}", awk], input=out, capture_output=True, text=True)
            self.assertEqual(r.stdout.strip(), pre)

    def test_script_syntax(self):
        self.assertEqual(subprocess.run(["sh", "-n", str(HELPER)]).returncode, 0)


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""0.49.x: a whole cluster with UNSYNCHRONIZED clocks (offsets of hours, in both directions): it is seen, leased, the backup copies and forwards, and the takeover works.
Real processes; DLLM_TEST_CLOCK_SKEW shifts the clock each process uses to sign and verify."""
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipapp
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
import _proc  # noqa: E402
from _speed import slow  # noqa: E402
from dllm import config, ha, orch_base  # noqa: E402
from dllm.orch_base import AgentError, Node  # noqa: E402
from ports import free_port  # noqa: E402

SECRET = "different-clocks-secret-1234567890"
KEY = "test-key-clocks-0123456789"
LAN = config.lan_ip()
SKEW = {"A": 0.0, "B": -1500.0, "n1": 5000.0, "n2": -4000.0}        # seconds relative to the real clock


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
@unittest.skipIf(LAN.startswith("127."), "a network IP that is not loopback is required")
class DifferentClocks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.procs = {}
        stage = cls.tmp / "src"
        shutil.copytree(Path(ROOT) / "dllm", stage / "dllm", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        cls.pyz = cls.tmp / "dllm.pyz"
        zipapp.create_archive(stage, cls.pyz, interpreter="/usr/bin/env python3", main="dllm.cli:main")
        cls.mock = os.path.join(HERE, "mockbin")
        (cls.tmp / "models").mkdir()
        ap, bp, ab, bb = free_port(), free_port(), free_port(), free_port()
        cls.m = {"A": {"id": "aaaaaaaaaaaaaaaa", "name": "A", "url": f"http://{LAN}:{ap}", "host": LAN, "port": ap, "beacon_port": ab, "priority": 1},
                 "B": {"id": "bbbbbbbbbbbbbbbb", "name": "B", "url": f"http://{LAN}:{bp}", "host": LAN, "port": bp, "beacon_port": bb, "priority": 2}}
        for name, other in (("A", "B"), ("B", "A")):
            home = cls.tmp / f"home-{name}"
            home.mkdir()
            c = dict(ha.DEFAULTS, enabled=True, failover_s=4.0, lease_ttl=5.0, tick_s=1.0, sync_s=2.0, peers=[cls.m[other]], **cls.m[name])
            (home / "config.json").write_text(json.dumps({"version": "x", "role": "orchestrator", "secret": SECRET, "ha": c}))
        cls.agent_ports = [free_port(), free_port()]
        for i, port in enumerate(cls.agent_ports):
            cls._spawn(f"n{i + 1}", {"DLLM_HOME": str(cls.tmp / f"home-n{i + 1}")}, [
                "agent", "--secret", SECRET, "--name", f"n{i + 1}", "--port", str(port), "--rpc-port", str(free_port()), "--bin-dir", cls.mock,
                "--backend", "cpu", "--mem-gb", "4", "--bw-gbps", "50", "--beacon-interval", "0.5",
                "--announce-to", f"{LAN}:{ab}", "--announce-to", f"{LAN}:{bb}"])

    @classmethod
    def _spawn(cls, name, env, args):
        skew = SKEW.get(name) if name in SKEW else SKEW.get(name.replace("orch", ""), 0.0)
        e = dict(os.environ, DLLM_INSECURE_NO_LOGIN="1", DLLM_NO_FIREWALL="1", DLLM_POWER_DRYRUN="1", DLLM_VIP_DRYRUN="1", DLLM_LANG="en",
                 DLLM_TEST_CLOCK_SKEW=str(skew), **env)
        log = open(cls.tmp / f"{name}.log", "w")
        cls.procs[name] = subprocess.Popen([sys.executable, str(cls.pyz)] + args, cwd=str(cls.tmp), env=e, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)

    @classmethod
    def _orch(cls, name):
        m = cls.m[name]
        cls._spawn(f"orch{name}", {"DLLM_HOME": str(cls.tmp / f"home-{name}")}, [
            "up", "--secret", SECRET, "--models-dir", str(cls.tmp / "models"), "--port", str(m["port"]), "--bin-dir", cls.mock,
            "--beacon-port", str(m["beacon_port"]), "--node-timeout", "4", "--probe-interval", "0.5", "--host", "0.0.0.0", "--api-key", KEY])

    @classmethod
    def tearDownClass(cls):
        import signal as _s
        for sig in (_s.SIGTERM, _proc.SIGKILL):
            for p in cls.procs.values():
                try:
                    _proc.killpg(p.pid, sig)
                except (ProcessLookupError, PermissionError):
                    pass
            time.sleep(1)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def logs(self):
        return "\n".join(f"--- {f.name}\n" + f.read_text(errors="replace")[-700:] for f in sorted(self.tmp.glob("*.log")))

    def wait(self, cond, timeout, what):
        end, last = time.time() + timeout, None
        while time.time() < end:
            try:
                r = cond()
                if r:
                    return r
            except Exception as e:
                last = e
            time.sleep(0.5)
        self.fail(f"timed out: {what} ({last})\n{self.logs()}")

    def api(self, name, path):
        c = http.client.HTTPConnection(LAN, self.m[name]["port"], timeout=10)
        c.request("GET", path, headers={"Authorization": f"Bearer {KEY}"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data or b"{}")

    def role(self, name):
        try:
            return ha.peer_request(SECRET, self.m[name]["url"], "GET", "/api/ha/peer/status", timeout=3)["role"]
        except (AgentError, OSError):
            return None

    def holder(self, i):
        return orch_base.call_agent(SECRET, Node(LAN, self.agent_ports[i]), "GET", "/info", timeout=3)["lease"]["holder"]

    def test_1_the_active_one_sees_and_leases_nodes_with_clocks_hours_apart(self):
        self._orch("A")
        self.wait(lambda: self.role("A") == "active", 40, "A active")
        self.wait(lambda: sum(n["up"] for n in self.api("A", "/api/state")[1]["nodes"]) == 2, 40, "A sees both nodes (+5000 s and -4000 s)")
        self.wait(lambda: all(self.holder(i) == self.m["A"]["id"] for i in (0, 1)), 30, "the nodes leased to A")

    def test_2_the_backup_with_another_clock_copies_and_forwards(self):
        self._orch("B")
        self.wait(lambda: self.role("B") == "standby", 40, "B on standby")
        self.wait(lambda: ha.peer_request(SECRET, self.m["B"]["url"], "GET", "/api/ha/peer/status")["synced"], 30, "B has copied the configuration (1500 s offset)")
        code, r = self.api("B", "/api/state")                                               # and it forwards to the active one (the real IP travels signed with the active one's time)
        self.assertEqual(code, 200)
        self.assertEqual(len(r["nodes"]), 2)

    def test_3_the_panel_warns_about_the_clocks_but_they_no_longer_stop_obeying_each_other(self):
        code, st = self.api("A", "/api/ha/status")
        self.assertEqual(code, 200)
        self.wait(lambda: set(self.api("A", "/api/ha/status")[1].get("clock_nodes", {})) == {"n1", "n2"}, 20, "warning for the two nodes with a different clock")
        self.assertIn("B", self.api("A", "/api/ha/status")[1]["clock_members"])

    def test_4_the_takeover_works_with_all_clocks_different(self):
        _proc.killpg(self.procs["orchA"].pid, _proc.SIGKILL)
        self.wait(lambda: self.role("B") == "active", 60, "B takes control")
        self.wait(lambda: all(self.holder(i) == self.m["B"]["id"] for i in (0, 1)), 30, "the nodes obey B")
        self.wait(lambda: sum(n["up"] for n in self.api("B", "/api/state")[1]["nodes"]) == 2, 30, "B sees both nodes")


if __name__ == "__main__":
    unittest.main()

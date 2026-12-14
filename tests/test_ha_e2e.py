# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""End-to-end high availability (0.49.0): two real orchestrators (A preferred and B on standby) and two mock nodes.
A is killed abruptly and B takes over; A comes back and stays on standby; orderly handover from B to A. Real processes from a dllm.pyz
(the takeover restarts the process, so a real executable is needed), with mock binaries."""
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
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402

SECRET = "secret-high-availability-1234567890"
KEY = "test-key-ha-0123456789"
GiB = 1 << 30


LAN = config.lan_ip()      # remote nodes have a network IP; loopback (127.x) ones are the orchestrator's own agents and are not leased


def member(name, prio, port, beacon, mid):
    return {"id": mid, "name": name, "url": f"http://{LAN}:{port}", "host": LAN, "port": port, "beacon_port": beacon, "priority": prio}


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
@unittest.skipIf(LAN.startswith("127."), "a non-loopback network IP is required")
class HAe2e(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.procs = {}
        cls.models = cls.tmp / "models"
        cls.models.mkdir()
        write_gguf(str(cls.models / "small.gguf"), 1 * GiB)
        stage = cls.tmp / "src"
        shutil.copytree(Path(ROOT) / "dllm", stage / "dllm", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        cls.pyz = cls.tmp / "dllm.pyz"
        zipapp.create_archive(stage, cls.pyz, interpreter="/usr/bin/env python3", main="dllm.cli:main")
        cls.mock = os.path.join(HERE, "mockbin")
        cls.ap, cls.bp = free_port(), free_port()
        cls.abeacon, cls.bbeacon = free_port(), free_port()
        cls.A = member("A", 1, cls.ap, cls.abeacon, "aaaaaaaaaaaaaaaa")
        cls.B = member("B", 2, cls.bp, cls.bbeacon, "bbbbbbbbbbbbbbbb")
        cls.agent_ports = [free_port(), free_port()]
        for name, m, other in (("A", cls.A, cls.B), ("B", cls.B, cls.A)):
            home = cls.tmp / f"home-{name}"
            home.mkdir()
            c = dict(ha.DEFAULTS, enabled=True, failover_s=4.0, lease_ttl=5.0, tick_s=1.0, sync_s=2.0, peers=[other], **m)
            (home / "config.json").write_text(json.dumps({"version": "x", "role": "orchestrator", "secret": SECRET, "ha": c}))
        for i, port in enumerate(cls.agent_ports):
            cls._spawn(f"n{i + 1}", {"DLLM_HOME": str(cls.tmp / f"home-n{i + 1}")}, [
                "agent", "--secret", SECRET, "--name", f"n{i + 1}", "--port", str(port), "--rpc-port", str(free_port()), "--bin-dir", cls.mock,
                "--backend", "cpu", "--mem-gb", "4", "--bw-gbps", "50", "--beacon-interval", "0.5",
                "--announce-to", f"{LAN}:{cls.abeacon}", "--announce-to", f"{LAN}:{cls.bbeacon}"])

    @classmethod
    def _spawn(cls, name, env, args):
        e = dict(os.environ, DLLM_INSECURE_NO_LOGIN="1", DLLM_NO_FIREWALL="1", DLLM_POWER_DRYRUN="1", DLLM_VIP_DRYRUN="1", DLLM_LANG="en", **env)
        log = open(cls.tmp / f"{name}.log", "w")
        cls.procs[name] = subprocess.Popen([sys.executable, str(cls.pyz)] + args, cwd=str(cls.tmp), env=e, stdout=log, stderr=subprocess.STDOUT,
                                           start_new_session=True)

    @classmethod
    def _orch(cls, name):
        m = cls.A if name == "A" else cls.B
        cls._spawn(f"orch{name}", {"DLLM_HOME": str(cls.tmp / f"home-{name}")}, [
            "up", "--secret", SECRET, "--models-dir", str(cls.models), "--port", str(m["port"]), "--bin-dir", cls.mock,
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

    # ---------------------------------------------------------------- utilities
    def logs(self):
        out = []
        for f in sorted(self.tmp.glob("*.log")):
            out.append(f"--- {f.name}\n" + f.read_text(errors="replace")[-900:])
        return "\n".join(out)

    def wait(self, cond, timeout, what):
        end = time.time() + timeout
        last = None
        while time.time() < end:
            try:
                r = cond()
                if r:
                    return r
            except Exception as e:
                last = e
            time.sleep(0.5)
        self.fail(f"timed out: {what} ({last})\n{self.logs()}")

    def status(self, m):
        return ha.peer_request(SECRET, m["url"], "GET", "/api/ha/peer/status", timeout=3)

    def role(self, m):
        try:
            return self.status(m)["role"]
        except (AgentError, OSError):
            return None

    def lease(self, i):
        return orch_base.call_agent(SECRET, Node(LAN, self.agent_ports[i]), "GET", "/info", timeout=3)["lease"]["holder"]

    def api(self, m, path):
        c = http.client.HTTPConnection(LAN, m["port"], timeout=10)
        c.request("GET", path, headers={"Authorization": f"Bearer {KEY}"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data or b"{}")

    # ---------------------------------------------------------------- scenario (in order)
    def test_1_the_first_to_start_rules_and_leases_the_nodes(self):
        self._orch("A")
        self.wait(lambda: self.role(self.A) == "active", 40, "A becomes active")
        self.wait(lambda: all(self.lease(i) == self.A["id"] for i in (0, 1)), 30, "both nodes leased to A")
        self.wait(lambda: sum(n["up"] for n in self.api(self.A, "/api/state")[1]["nodes"]) == 2, 30, "A sees its two nodes")
        info = orch_base.call_agent(SECRET, Node(LAN, self.agent_ports[0]), "GET", "/info")
        self.assertTrue(info["ha"])

    def test_2_the_second_waits_and_copies_the_configuration(self):
        self._orch("B")
        self.wait(lambda: self.role(self.B) == "standby", 40, "B on standby")
        self.wait(lambda: self.status(self.B).get("synced"), 30, "B has copied the active one's configuration")
        code, body = self.api(self.B, "/api/state")
        self.assertEqual(code, 200)                                                       # on standby it does not rule, but it serves by forwarding to the active one
        self.assertTrue(body.get("nodes"))
        self.assertEqual(self.lease(0), self.A["id"])                                     # and the nodes still belong to A

    def test_3_if_the_active_dies_abruptly_the_other_takes_control(self):
        _proc.killpg(self.procs["orchA"].pid, _proc.SIGKILL)
        self.wait(lambda: self.role(self.A) is None, 10, "A has died")
        self.wait(lambda: self.role(self.B) == "active", 60, "B takes control")
        self.wait(lambda: all(self.lease(i) == self.B["id"] for i in (0, 1)), 30, "the nodes now obey B")
        self.wait(lambda: sum(n["up"] for n in self.api(self.B, "/api/state")[1]["nodes"]) == 2, 30, "B sees and controls its two nodes")

    def test_4_the_former_active_returns_and_stays_on_standby(self):
        self._orch("A")
        self.wait(lambda: self.role(self.A) == "standby", 40, "A returns as a standby orchestrator")
        self.assertEqual(self.role(self.B), "active")
        self.assertEqual(self.lease(0), self.B["id"])                                     # unchanged: it does not take control away

    def test_5_orderly_handover_to_the_preferred_one(self):
        self.wait(lambda: self.status(self.A).get("synced"), 30, "A has copied B's configuration")
        t0 = time.time()
        ha.peer_request(SECRET, self.B["url"], "POST", "/api/ha/peer/stepdown", {}, timeout=10)
        self.wait(lambda: self.role(self.A) == "active", 40, "A takes control after the handover")
        self.assertLess(time.time() - t0, 40)
        self.wait(lambda: all(self.lease(i) == self.A["id"] for i in (0, 1)), 30, "the nodes return to A")
        self.wait(lambda: self.role(self.B) == "standby", 40, "B stays on standby")

    def test_6_stopping_the_service_hands_over_control(self):
        """SIGTERM (what `systemctl stop` sends) to the active one: it releases the nodes and the standby takes over without waiting for anything to expire."""
        self.wait(lambda: self.status(self.B).get("synced"), 30, "B has a copy")
        t0 = time.time()
        _proc.killpg(self.procs["orchA"].pid, __import__("signal").SIGTERM)
        self.wait(lambda: self.role(self.B) == "active", 30, "B rules after A stops")
        self.assertLess(time.time() - t0, 8.0)                                                 # without waiting for the failure takeover (>= 9 s in this test)
        self.assertIn("orderly stop", (self.tmp / "orchA.log").read_text(errors="replace"))
        self.wait(lambda: all(self.lease(i) == self.B["id"] for i in (0, 1)), 20, "the nodes belong to B")

    def post(self, m, path, body=None):
        c = http.client.HTTPConnection(LAN, m["port"], timeout=10)
        c.request("POST", path, body=json.dumps(body or {}), headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data or b"{}")

    def test_7_a_standby_in_maintenance_does_not_take_control_even_if_the_active_goes_down(self):
        self._orch("A")                                                                      # A (preferred) returns and stays on standby after test_6's stop
        self.wait(lambda: self.role(self.A) == "standby", 60, "A returns on standby")
        self.wait(lambda: self.status(self.A).get("synced"), 30, "A has a copy")
        self.assertEqual(self.role(self.B), "active")
        code, r = self.post(self.B, "/api/ha/maintenance", {"id": self.A["id"], "on": True})
        self.assertEqual(code, 200, r)
        self.wait(lambda: self.status(self.A).get("maintenance"), 30, "A adopts maintenance mode")
        _proc.killpg(self.procs["orchB"].pid, _proc.SIGKILL)                                  # the active one goes down abruptly
        self.wait(lambda: self.role(self.B) is None, 10, "B has died")
        time.sleep(14)                                                                        # longer than failover_s (4) + lease expiry (5)
        self.assertEqual(self.role(self.A), "standby")                                        # A does not take command
        self.assertIn("maintenance", self.status(self.A)["state"])
        self.assertEqual(self.post(self.A, "/api/ha/peer/takeover")[0], 401)                  # (unsigned does not get in); the signed request is rejected with 409:
        with self.assertRaises(AgentError) as e:
            ha.peer_request(SECRET, self.A["url"], "POST", "/api/ha/peer/takeover", {}, timeout=5)
        self.assertEqual(e.exception.status, 409)
        # B returns (starting, A on standby and in maintenance): B rules; once A is taken out of maintenance it can take over from it
        self._orch("B")
        self.wait(lambda: self.role(self.B) == "active", 60, "B is back in command")
        code, r = self.post(self.B, "/api/ha/maintenance", {"id": self.A["id"], "on": False})
        self.assertEqual(code, 200, r)
        self.wait(lambda: not self.status(self.A).get("maintenance"), 30, "A leaves maintenance")
        _proc.killpg(self.procs["orchB"].pid, _proc.SIGKILL)
        self.wait(lambda: self.role(self.A) == "active", 60, "now A does take control")


if __name__ == "__main__":
    unittest.main()

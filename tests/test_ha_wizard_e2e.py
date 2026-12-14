# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""High-availability wizard end to end (0.49.0): two NEW orchestrators with different secrets become a group
using only the panel API (enable → invite → join → hand over to a specific one → priority → remove → disable). Real processes."""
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
from dllm import config, orch_base
from dllm.orch_base import AgentError  # noqa: E402
from dllm.orch_base import Node  # noqa: E402
from make_gguf import write_gguf  # noqa: E402
from ports import free_port  # noqa: E402

KEY = "test-key-wizard-0123456789"
LAN = config.lan_ip()


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
@unittest.skipIf(LAN.startswith("127."), "a network IP that is not loopback is required")
class HAwizard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.procs = {}
        cls.models = cls.tmp / "models"
        cls.models.mkdir()
        write_gguf(str(cls.models / "small.gguf"), 1 << 30)
        stage = cls.tmp / "src"
        shutil.copytree(Path(ROOT) / "dllm", stage / "dllm", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        cls.pyz = cls.tmp / "dllm.pyz"
        zipapp.create_archive(stage, cls.pyz, interpreter="/usr/bin/env python3", main="dllm.cli:main")
        cls.mock = os.path.join(HERE, "mockbin")
        cls.X = {"name": "X", "port": free_port(), "beacon": free_port(), "secret": "orchestrator-x-secret-1234567890"}
        cls.Y = {"name": "Y", "port": free_port(), "beacon": free_port(), "secret": "orchestrator-y-secret-1234567890"}
        cls.agent_ports = [free_port(), free_port()]
        for o in (cls.X, cls.Y):
            home = cls.tmp / f"home-{o['name']}"
            home.mkdir()
            (home / "config.json").write_text(json.dumps({"version": "x", "role": "orchestrator", "secret": o["secret"]}))
            o["home"] = home
        cls.cmds = []
        for i, port in enumerate(cls.agent_ports):       # the nodes belong to X; Y will receive them when it copies their secret
            cls.cmds.append([
                "agent", "--secret", cls.X["secret"], "--name", f"n{i + 1}", "--port", str(port), "--rpc-port", str(free_port()),
                "--bin-dir", cls.mock, "--backend", "cpu", "--mem-gb", "4", "--bw-gbps", "50", "--beacon-interval", "0.5",
                "--announce-to", f"{LAN}:{cls.X['beacon']}", "--announce-to", f"{LAN}:{cls.Y['beacon']}"])
            cls._spawn(f"n{i + 1}", {"DLLM_HOME": str(cls.tmp / f"home-n{i + 1}")}, cls.cmds[-1])

    @classmethod
    def _spawn(cls, name, env, args):
        e = dict(os.environ, DLLM_INSECURE_NO_LOGIN="1", DLLM_NO_FIREWALL="1", DLLM_POWER_DRYRUN="1", DLLM_VIP_DRYRUN="1", DLLM_LANG="en", **env)
        log = open(cls.tmp / f"{name}.log", "w")
        cls.procs[name] = subprocess.Popen([sys.executable, str(cls.pyz)] + args, cwd=str(cls.tmp), env=e, stdout=log, stderr=subprocess.STDOUT,
                                           start_new_session=True)

    @classmethod
    def _orch(cls, o):
        cls._spawn(f"orch{o['name']}", {"DLLM_HOME": str(o["home"])}, [
            "up", "--secret", o["secret"], "--models-dir", str(cls.models), "--port", str(o["port"]), "--bin-dir", cls.mock,
            "--beacon-port", str(o["beacon"]), "--node-timeout", "4", "--probe-interval", "0.5", "--host", "0.0.0.0", "--api-key", KEY])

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
        return "\n".join(f"--- {f.name}\n" + f.read_text(errors="replace")[-2500:] for f in sorted(self.tmp.glob("*.log")))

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

    def api(self, o, method, path, body=None):
        c = http.client.HTTPConnection(LAN, o["port"], timeout=15)
        c.request(method, path, body=json.dumps(body).encode() if body is not None else None,
                  headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data or b"{}")

    def ok(self, o, method, path, body=None):
        code, r = self.api(o, method, path, body)
        self.assertEqual(code, 200, f"{path}: {r}")
        return r

    def role(self, o):
        try:
            code, r = self.api(o, "GET", "/api/ha/status")
            if code == 200:
                return r.get("role")
            code, r = self.api(o, "GET", "/api/ha/active")
            return r.get("role")
        except OSError:
            return None

    def holder(self, i):
        return orch_base.call_agent(self.X["secret"], Node(LAN, self.agent_ports[i]), "GET", "/info", timeout=3)["lease"]["holder"]

    def lease(self, i):
        return self.info(i)["lease"]["holder"]

    def info(self, i):
        return orch_base.call_agent(self.cur_secret, Node(LAN, self.agent_ports[i]), "GET", "/info", timeout=3)

    # ---------------------------------------------------------------- scenario (in order)
    def test_1_without_high_availability_the_panel_offers_it(self):
        self._orch(self.X)
        self.wait(lambda: self.api(self.X, "GET", "/api/ha/status")[0] == 200, 40, "X starts")
        r = self.ok(self.X, "GET", "/api/ha/status")
        self.assertEqual((r["enabled"], r["role"]), (False, "off"))
        self.assertTrue(r["suggest"]["url"].startswith("http://"))
        self.assertEqual(self.api(self.X, "POST", "/api/ha/invite", {})[0], 409)          # there is no cluster yet
        c = http.client.HTTPConnection(LAN, self.X["port"], timeout=5)                     # the probe is public and says it is a free orchestrator
        c.request("GET", "/api/ha/probe")
        probe = json.loads(c.getresponse().read())
        self.assertEqual((probe["kind"], probe["ha"]), ("orchestrator", False))

    def test_2_creating_leaves_the_cluster_pending_and_it_activates_when_the_second_joins(self):
        r = self.ok(self.X, "POST", "/api/ha/create", {"cluster_name": "Home", "name": "Main"})
        self.assertEqual((r["role"], r["pending"], r["cluster_name"]), ("pending", True, "Home"))
        self.assertEqual(len(r["cluster_id"]), 16)
        type(self).cid = r["cluster_id"]
        self.assertTrue(r["invite"]["code"].startswith("dllmha."))
        self.assertEqual(self.api(self.X, "POST", "/api/ha/create", {"cluster_name": "Other"})[0], 409)
        st = self.ok(self.X, "GET", "/api/ha/status")
        self.assertEqual(st["role"], "pending")                                           # an HA with a single orchestrator does not exist
        type(self).code = r["invite"]["code"]
        self._orch(self.Y)
        self.wait(lambda: self.api(self.Y, "GET", "/api/ha/status")[0] == 200, 40, "Y starts (new orchestrator)")
        bad = self.api(self.Y, "POST", "/api/ha/accept", {"code": self.code[:-3] + "xyz", "name": "Backup"})
        self.assertEqual(bad[0], 400)
        r = self.ok(self.Y, "POST", "/api/ha/accept", {"code": self.code, "name": "Backup"})
        self.assertEqual(r["priority"], 2)
        self.wait(lambda: self.role(self.Y) == "standby", 60, "Y on standby")
        self.wait(lambda: self.role(self.X) == "active", 60, "X becomes active when the second one joins (the cluster now exists)")
        type(self).cur_secret = json.loads((self.Y["home"] / "config.json").read_text())["secret"]
        st = self.ok(self.X, "GET", "/api/ha/status")
        self.assertEqual(st["cluster_id"], self.cid)                                      # the ID is the same in all members
        self.assertEqual([(m["name"], m["role"]) for m in st["members"]], [("Main", "active"), ("Backup", "standby")])
        self.assertGreaterEqual(st["gen"], 2)

    def test_3_nodes_learn_the_list_with_its_generation_and_the_id(self):
        st = self.ok(self.X, "GET", "/api/ha/status")
        self.wait(lambda: all(self.info(i)["ha_gen"] == st["gen"] and self.info(i)["cluster_id"] == self.cid for i in (0, 1)), 40,
                  "the nodes know the generation and cluster ID")
        self.assertEqual(self.info(0)["cluster_name"], "Home")
        self.wait(lambda: self.ok(self.X, "GET", "/api/ha/status")["pending_nodes"] == [], 30, "the panel no longer warns about pending nodes")   # (the active one's probe runs one cycle behind)
        # an older list is not valid (it is sent as the lease holder, so that it is the age that gets rejected)
        prev, orch_base.HOLDER = orch_base.HOLDER, st["id"]
        try:
            with self.assertRaises(AgentError) as e:
                orch_base.call_agent(self.cur_secret, Node(LAN, self.agent_ports[0]), "POST", "/ha/peers", {"enabled": True, "peers": [], "gen": 1}, timeout=3)
            self.assertEqual(e.exception.status, 409)
            self.assertIn("older than the stored one", str(e.exception))
        finally:
            orch_base.HOLDER = prev

    def test_4_the_standby_page_shows_in_a_browser(self):
        c = http.client.HTTPConnection(LAN, self.Y["port"], timeout=5)
        c.request("GET", "/ha-status", headers={"Accept": "text/html"})
        r = c.getresponse()
        body = r.read().decode()
        self.assertEqual(r.status, 200)
        self.assertIn("on standby", body)
        self.assertIn("Main", body)

    def test_5_change_priority_and_hand_over_to_a_specific_member(self):
        st = self.ok(self.X, "GET", "/api/ha/status")
        yid = next(m["id"] for m in st["members"] if m["name"] == "Backup")
        gen0 = st["gen"]
        self.assertEqual(self.api(self.X, "POST", "/api/ha/priority", {"id": yid, "priority": 1})[0], 400)   # taken
        self.ok(self.X, "POST", "/api/ha/priority", {"id": yid, "priority": 4})
        self.wait(lambda: self.ok(self.X, "GET", "/api/ha/status")["members"][1]["priority"] == 4, 10, "prioridad")
        self.assertGreater(self.ok(self.X, "GET", "/api/ha/status")["gen"], gen0)         # changing the list raises the generation
        self.ok(self.X, "POST", "/api/ha/stepdown", {"to": yid})
        self.wait(lambda: self.role(self.Y) == "active", 60, "Y takes control")
        self.wait(lambda: self.role(self.X) == "standby", 60, "X stays on standby")
        self.wait(lambda: all(self.lease(i) == yid for i in (0, 1)), 40, "the nodes obey Y")
        self.wait(lambda: sum(n["up"] for n in self.api(self.Y, "GET", "/api/state")[1].get("nodes", [])) == 2, 40, "Y sees and controls its two nodes")

    def test_6_removing_the_second_to_last_dissolves_the_cluster_and_nodes_stay_with_the_remaining_one(self):
        st = self.ok(self.Y, "GET", "/api/ha/status")
        xid = next(m["id"] for m in st["members"] if m["name"] == "Main")
        self.ok(self.Y, "POST", "/api/ha/remove", {"id": xid})                           # a single orchestrator remains: the cluster dissolves by itself
        def off(o):
            code, r = self.api(o, "GET", "/api/ha/status")
            return code == 200 and r.get("role") == "off"
        self.wait(lambda: off(self.X), 60, "X returns as a normal orchestrator")
        self.wait(lambda: off(self.Y), 60, "Y without HA")
        self.wait(lambda: all(not self.info(i)["ha"] and self.info(i)["cluster_id"] == "" for i in (0, 1)), 40, "the nodes stop requiring a lease")
        self.wait(lambda: sum(n["up"] for n in self.api(self.Y, "GET", "/api/state")[1].get("nodes", [])) == 2, 40, "the nodes are still Y's")
        self.assertIsNone(self.ok(self.Y, "GET", "/api/ha/status")["tombstone"])          # they were connected: no tombstone needed

    def test_7_dissolving_with_a_node_off_leaves_a_tombstone_and_notifies_when_it_returns(self):
        # Y creates another cluster and X (which left with its own secret) joins again
        r = self.ok(self.Y, "POST", "/api/ha/create", {"cluster_name": "Home2", "name": "Y2"})
        self.wait(lambda: self.api(self.X, "GET", "/api/ha/status")[0] == 200, 20, "X responds")
        self.ok(self.X, "POST", "/api/ha/accept", {"code": r["invite"]["code"], "name": "X2"})
        self.wait(lambda: self.role(self.X) == "standby", 60, "X2 on standby")
        self.wait(lambda: self.role(self.Y) == "active", 60, "Y2 active")
        self.wait(lambda: all(self.info(i)["cluster_name"] == "Home2" for i in (0, 1)), 40, "the nodes know the new cluster")
        cmd = self.cmds[1]
        _proc.killpg(self.procs["n2"].pid, _proc.SIGKILL)                                  # node 2 shuts down
        self.wait(lambda: sum(n["up"] for n in self.api(self.Y, "GET", "/api/state")[1]["nodes"]) == 1, 30, "Y sees node 2 go down")
        code, body = self.api(self.Y, "POST", "/api/ha/dissolve", {"confirm": "another name"})
        self.assertEqual(code, 400)                                                         # the cluster name must be typed
        out = self.ok(self.Y, "POST", "/api/ha/dissolve", {"confirm": "Home2"})
        self.assertEqual(out["pending"], 1)
        self.wait(lambda: self.api(self.Y, "GET", "/api/ha/status")[0] == 200 and self.ok(self.Y, "GET", "/api/ha/status")["role"] == "off", 60, "Y without HA")
        t = self.ok(self.Y, "GET", "/api/ha/status")["tombstone"]
        self.assertEqual([p["name"] for p in t["pending"]], ["n2"])
        self.assertFalse(self.info(0)["ha"])                                                # the connected one already found out
        self.cmds[1] and self._spawn("n2", {"DLLM_HOME": str(self.tmp / "home-n2")}, cmd)  # node 2 comes back
        self.wait(lambda: self.ok(self.Y, "GET", "/api/ha/status")["tombstone"] is None, 60, "the tombstone completes when the node returns")
        self.wait(lambda: not self.info(1)["ha"] and self.info(1)["cluster_id"] == "", 30, "node 2 knows the cluster was dissolved")

    def test_8_reset_leaves_nodes_and_orchestrator_ready_to_link_again(self):
        self.wait(lambda: self.api(self.Y, "GET", "/api/ha/status")[0] == 200, 20, "Y responds")
        users_before = (self.Y["home"] / "users.json").exists()
        self.assertEqual(self.api(self.Y, "POST", "/api/ha/reset", {"confirm": "no", "password": "x"})[0], 400)         # confirmation name
        self.assertEqual(self.api(self.Y, "POST", "/api/ha/reset", {"confirm": "DELETE", "password": "wrong"})[0], 403)  # admin password
        old = json.loads((self.Y["home"] / "config.json").read_text())["secret"]
        out = self.ok(self.Y, "POST", "/api/ha/reset", {"confirm": "DELETE", "password": "admin"})
        self.assertEqual(out["released"], 2)
        self.wait(lambda: json.loads((self.Y["home"] / "config.json").read_text())["secret"] != old, 20, "new secret")
        self.assertEqual((self.Y["home"] / "users.json").exists(), users_before)           # keeps users and keys
        for i in (0, 1):                                                                    # the nodes no longer obey the old secret
            with self.assertRaises(AgentError) as e:
                orch_base.call_agent(old, Node(LAN, self.agent_ports[i]), "GET", "/info", timeout=3)
            self.assertIn(e.exception.status, (401, 403, 503))
        self.wait(lambda: self.api(self.Y, "GET", "/api/state")[0] == 200, 60, "Y is back")


if __name__ == "__main__":
    unittest.main()

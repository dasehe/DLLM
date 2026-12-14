# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""0.49.x: cluster ID, versioned member list, creation with at least two orchestrators, dissolve with a tombstone, reset and node release."""
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import agent as A, config, ha, ha_admin, orch_base  # noqa: E402
from dllm.orch_base import AgentError, Registry  # noqa: E402

SECRET = "test-secret-123456789012345"


def fake_agent(ha_state=None):
    a = types.SimpleNamespace(lock=threading.Lock(), lease={"holder": None, "epoch": 0, "until": 0.0, "ip": None},
                              ha=ha_state or {"enabled": False, "peers": [], "gen": 0, "cluster_id": "", "cluster_name": ""}, allow={"10.0.0.1", "127.0.0.1"},
                              announce=["10.0.0.1:50999"], beacon_port=50999, config_file="x", a=types.SimpleNamespace(restrict_pair=True), _resolved=set())
    a.sync_firewall = mock.Mock()
    a.set_ha_peers = types.MethodType(A.Agent.set_ha_peers, a)
    a.release = types.MethodType(A.Agent.release, a)
    a.rpcs = {}
    a.stop_rpc = mock.Mock()
    a.adopt = lambda d: None
    return a


class Agent(unittest.TestCase):
    def peers(self, *hosts):
        return [{"id": h, "host": h, "beacon_port": 50999} for h in hosts]

    def test_cluster_id_is_stable_and_does_not_reveal_the_secret(self):
        cid = ha.cluster_id(SECRET)
        self.assertEqual(cid, ha.cluster_id(SECRET))
        self.assertEqual(len(cid), 16)
        self.assertNotIn(SECRET[:6], cid)
        self.assertNotEqual(cid, ha.cluster_id(SECRET + "x"))

    def test_node_rejects_an_older_list_and_accepts_an_equal_or_newer_one(self):
        a = fake_agent()
        with mock.patch.object(config, "load", return_value={}), mock.patch.object(config, "save"):
            a.set_ha_peers({"peers": self.peers("10.0.0.1", "10.0.0.2"), "gen": 5, "cluster_id": "abc", "cluster_name": "Casa"})
            self.assertEqual((a.ha["gen"], a.ha["cluster_id"], a.ha["cluster_name"]), (5, "abc", "Casa"))
            with self.assertRaises(A.StaleList):
                a.set_ha_peers({"peers": self.peers("10.0.0.1"), "gen": 4})        # an old copy cannot remove members
            self.assertEqual(sorted(a.allow), ["10.0.0.1", "10.0.0.2", "127.0.0.1"])
            a.set_ha_peers({"peers": self.peers("10.0.0.1", "10.0.0.2"), "gen": 5})   # same generation: accepted (resend)
            a.set_ha_peers({"peers": self.peers("10.0.0.1", "10.0.0.2", "10.0.0.3"), "gen": 6})
        self.assertIn("10.0.0.3", a.allow)

    def test_list_with_a_host_name_is_resolved_to_ips(self):
        a = fake_agent()
        with mock.patch.object(config, "load", return_value={}), mock.patch.object(config, "save"), \
                mock.patch.object(A.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("10.0.0.7", 0))]):
            a.set_ha_peers({"peers": [{"id": "x", "host": "orq2.casa.lan", "beacon_port": 50999}], "gen": 1})
        self.assertIn("10.0.0.7", a.allow)
        self.assertEqual(a.announce, ["orq2.casa.lan:50999"])                      # the announcement uses the name (resolved when sending)

    def test_dissolution_leaves_only_the_remaining_orchestrator_and_bumps_the_generation(self):
        a = fake_agent()
        with mock.patch.object(config, "load", return_value={}), mock.patch.object(config, "save"):
            a.set_ha_peers({"peers": self.peers("10.0.0.1", "10.0.0.2"), "gen": 3, "cluster_id": "abc"})
            a.set_ha_peers({"enabled": False, "peers": self.peers("10.0.0.2"), "gen": 4, "state": "dissolved", "cluster_id": ""})
        self.assertEqual(sorted(a.allow), ["10.0.0.2", "127.0.0.1"])
        self.assertFalse(a.ha["enabled"])
        self.assertEqual(a.ha["cluster_id"], "")

    def test_releasing_the_node_leaves_it_unpaired(self):
        a = fake_agent()
        saved = {}
        cfg = {"secret": SECRET, "agent": {"announce_to": ["10.0.0.1:50999"], "allow_ip": ["10.0.0.1"], "ha": {"enabled": True}}}
        with mock.patch.object(config, "load", return_value=cfg), mock.patch.object(config, "save", side_effect=saved.update), \
                mock.patch.object(A.pairing, "NodePairing", return_value="PAIRING"):
            a.secret = SECRET
            a.release()
        self.assertEqual(a.secret, "")
        self.assertEqual(a.pairing, "PAIRING")
        self.assertEqual((a.allow, a.announce), (set(), []))
        self.assertNotIn("secret", saved)
        self.assertEqual(saved["agent"]["allow_ip"], [])
        self.assertNotIn("ha", saved["agent"])
        a.sync_firewall.assert_called()                                            # and the firewall opens again to the local network so it can be claimed


class Cluster(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        config.save({"version": "x", "role": "orchestrator", "secret": SECRET, "orchestrator": {"port": 8080, "beacon_port": 50999}})
        self.events = []
        self.cl = types.SimpleNamespace(shutdown=mock.Mock(), inventory=lambda: [], reg=Registry(SECRET), event=lambda m, **k: self.events.append(m))
        for n in (("10.0.1.1", 8765, "uid-1"), ("10.0.1.2", 8765, "uid-2")):
            node = self.cl.reg.add(n[0], n[1])
            node.uid, node.last_seen = n[2], time.time()
            node.info = {"name": n[2]}

    def test_create_leaves_the_cluster_pending_without_activating_HA(self):
        c = ha_admin.create("Casa", "Principal", "http://10.0.0.1:8080")
        self.assertTrue(c["pending"])
        self.assertFalse(c["enabled"])
        self.assertEqual((c["cluster_name"], c["gen"]), ("Casa", 1))
        self.assertEqual(ha.decide_role(SECRET), "off")                              # without a second orchestrator there is no HA
        with self.assertRaises(ValueError):
            ha_admin.create("Otro", "x")                                              # one is already pending
        ha_admin.cancel_pending()
        self.assertFalse(ha.conf()["pending"])
        with self.assertRaises(ValueError):
            ha_admin.create("   ", "x")                                               # the cluster needs a name
        with self.assertRaises(ValueError):
            ha_admin.cancel_pending()                                                 # and there is nothing left to cancel

    def test_when_the_second_joins_the_cluster_is_activated(self):
        ha_admin.create("Casa", "Principal", "http://10.0.0.1:8080")
        pend = ha_admin.Pending(self.cl, SECRET)
        token = ha.decode_code(pend.invite()["code"])[1]
        m = ha.member(dict(ha.DEFAULTS, **ha.new_identity("Reserva", 2, "http://10.0.0.2:8080")))
        req = {"tid": ha._tid(token), "nonce": "n", "member": m}
        req["mac"] = ha._mac(token, "join", "n", json.dumps(m, sort_keys=True))
        with mock.patch.object(ha_admin, "probe_orchestrator", return_value={}), mock.patch.object(ha, "restart_soon_as") as rs:
            code, r = pend.join_accept(json.dumps(req).encode())
            self.assertEqual(code, 200)
            self.assertTrue(ha.conf()["pending"])                                    # there is no cluster until the second one confirms
            rs.assert_not_called()
            self.assertEqual(pend.confirm_join(m["id"])[0], 200)
        c = ha.conf()
        self.assertTrue(c["enabled"] and not c["pending"])
        self.assertEqual(len(c["peers"]), 1)
        self.assertEqual(r["meta"]["cluster_id"], ha.cluster_id(SECRET))
        self.assertGreater(r["meta"]["gen"], 1)                                      # adding a member = new generation
        rs.assert_called_once_with("active", self.cl, delay=1.5)

    def test_the_second_must_be_a_reachable_orchestrator(self):
        ha_admin.create("Casa", "Principal", "http://10.0.0.1:8080")
        pend = ha_admin.Pending(self.cl, SECRET)
        token = ha.decode_code(pend.invite()["code"])[1]
        m = ha.member(dict(ha.DEFAULTS, **ha.new_identity("Reserva", 2, "http://10.0.0.2:8080")))
        req = {"tid": ha._tid(token), "nonce": "n", "member": m}
        req["mac"] = ha._mac(token, "join", "n", json.dumps(m, sort_keys=True))
        with mock.patch.object(ha_admin, "probe_orchestrator", side_effect=ValueError("does not answer like a DLLM orchestrator")):
            code, r = pend.join_accept(json.dumps(req).encode())
        self.assertEqual(code, 400)
        self.assertIn("orchestrator", r["error"])
        self.assertTrue(ha.conf()["pending"])                                        # the invitation was not spent and the cluster is still pending
        with mock.patch.object(ha_admin, "probe_orchestrator", return_value={}), mock.patch.object(ha, "restart_soon_as"):
            self.assertEqual(pend.join_accept(json.dumps(req).encode())[0], 200)
        # if the second one never confirms, no ghost member is left
        self.assertEqual(ha.conf()["peers"], [])
        self.assertTrue(ha.conf()["pending"])

    def test_probe_rejects_what_is_not_a_free_orchestrator(self):
        class R:
            def __init__(s, data):
                s.data = data

            def read(s):
                return json.dumps(s.data).encode()

        def conn(data):
            c = mock.Mock()
            c.getresponse.return_value = R(data)
            return c
        for data, msg in (({"x": 1}, "does not answer like a DLLM orchestrator"), ({"dllm": True, "kind": "orchestrator", "ha": True}, "is already part of a high-availability group")):
            with mock.patch("http.client.HTTPConnection", return_value=conn(data)):
                with self.assertRaises(ValueError) as e:
                    ha_admin.probe_orchestrator("http://10.0.0.2:8080")
            self.assertIn(msg, str(e.exception))
        with mock.patch("http.client.HTTPConnection", return_value=conn({"dllm": True, "kind": "orchestrator", "ha": False})):
            self.assertTrue(ha_admin.probe_orchestrator("http://10.0.0.2:8080")["dllm"])
        with self.assertRaises(ValueError):
            ha_admin.probe_orchestrator("ftp://10.0.0.2")

    def _grupo(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("A", 1, "http://10.0.0.1:8080"))
        c.update(cluster_name="Casa", gen=3, peers=[{"id": "b", "name": "B", "url": "http://10.0.0.2:8080", "host": "10.0.0.2", "port": 8080,
                                                      "beacon_port": 50999, "priority": 2}])
        ha.save_conf(c)
        return ha.HAActive(self.cl, self.cl.reg, SECRET)

    def test_dissolve_notifies_connected_nodes_and_leaves_a_tombstone_for_the_ones_that_are_off(self):
        act = self._grupo()
        seen = []

        def fake(secret, node, method, path, body=None, timeout=0):
            if node.host == "10.0.1.2":
                raise OSError("apagado")
            seen.append((node.host, path, body))
            return {}
        with mock.patch.object(ha, "call_agent", fake), mock.patch.object(ha_admin, "call_agent", fake), mock.patch.object(ha, "peer_request") as pr:
            out = ha_admin.dissolve(act, None)
        self.assertEqual(out["pending"], 1)
        push = next(x for x in seen if x[1] == "/ha/peers")
        self.assertFalse(push[2]["enabled"])
        self.assertEqual(push[2]["gen"], 4)                                         # new generation: nodes discard earlier lists
        self.assertEqual([p["host"] for p in push[2]["peers"]], ["10.0.0.1"])      # they keep this orchestrator
        pr.assert_called_once()                                                      # the other member receives "leave the group"
        c = ha.conf()
        self.assertFalse(c["enabled"])
        self.assertEqual(c["peers"], [])
        t = c["tombstone"]
        self.assertEqual((t["mode"], t["gen"], [p["host"] for p in t["pending"]]), ("dissolved", 4, ["10.0.1.2"]))

    def test_no_pending_nodes_means_no_tombstone(self):
        act = self._grupo()
        with mock.patch.object(ha_admin, "call_agent", return_value={}), mock.patch.object(ha, "peer_request"):
            out = ha_admin.dissolve(act, None)
        self.assertEqual(out["pending"], 0)
        self.assertIsNone(ha.conf()["tombstone"])

    def test_the_tombstone_notifies_the_node_when_it_returns_and_cleans_itself_up(self):
        act = self._grupo()
        down = {"10.0.1.2"}
        calls = []

        def fake(secret, node, method, path, body=None, timeout=0):
            if node.host in down:
                raise OSError("apagado")
            calls.append((node.host, path, body))
            return {}
        with mock.patch.object(ha_admin, "call_agent", fake), mock.patch.object(ha, "peer_request"):
            ha_admin.dissolve(act, None)
        w = ha_admin.TombstoneWorker(self.cl)
        with mock.patch.object(ha_admin, "call_agent", fake):
            w.tick()
            self.assertEqual(len(ha.conf()["tombstone"]["pending"]), 1)               # sigue apagado
            down.clear()
            calls.clear()
            w.tick()
        self.assertIsNone(ha.conf()["tombstone"])
        self.assertTrue(any(c[1] == "/ha/peers" and c[2]["state"] == "dissolved" and c[2]["gen"] == 4 for c in calls))
        self.assertTrue(any("tombstone" in e and "completed" in e for e in self.events))

    def test_the_tombstone_can_be_dismissed_by_hand(self):
        act = self._grupo()
        with mock.patch.object(ha_admin, "call_agent", side_effect=OSError), mock.patch.object(ha, "peer_request"):
            ha_admin.dissolve(act, None)
        self.assertEqual(ha_admin.tombstone_view()["pending"][0]["host"], "10.0.1.1")
        ha_admin.tombstone_delete()
        self.assertIsNone(ha_admin.tombstone_view())
        with self.assertRaises(ValueError):
            ha_admin.tombstone_delete()

    def test_dissolving_and_leaving_the_nodes_to_another_hands_over_control_and_that_one_dissolves(self):
        act = self._grupo()
        with mock.patch.object(act, "stepdown", return_value=(200, {})) as sd:
            out = ha_admin.dissolve(act, "b")
        sd.assert_called_once_with("b", dissolve=True)
        self.assertTrue(out["handover"])
        with self.assertRaises(ValueError):
            ha_admin.dissolve(act, "does-not-exist")
        # the one receiving the request knows it must dissolve when it takes over
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        st.takeover({"dissolve": True})
        self.assertTrue(st.then_dissolve and st.requested)

    def test_reset_keeps_users_and_leaves_a_new_secret_and_a_tombstone_with_the_old_one(self):
        act = self._grupo()
        (self.home / "users.json").write_text('{"admin": 1}')
        (self.home / "loaded.json").write_text("[]")
        (self.home / "nodes_added.json").write_text("[]")
        down = {"10.0.1.2"}

        def fake(secret, node, method, path, body=None, timeout=0):
            if node.host in down:
                raise OSError("apagado")
            return {}
        self.cl.reg.secret = SECRET
        with mock.patch.object(ha_admin, "call_agent", fake), mock.patch.object(ha, "peer_request"), mock.patch.object(ha_admin.backup, "make_safety", return_value="x.bak"):
            out = ha_admin.reset_cluster(self.cl, act)
        self.assertEqual((out["released"], out["pending"]), (1, 1))
        new = config.load()["secret"]
        self.assertNotEqual(new, SECRET)
        self.assertEqual(json.loads((self.home / "cluster.json").read_text())["secret"], new)
        self.assertTrue((self.home / "users.json").exists())                          # keeps users, keys and settings
        self.assertFalse((self.home / "loaded.json").exists())
        self.assertFalse((self.home / "nodes_added.json").exists())
        t = ha.conf()["tombstone"]
        self.assertEqual((t["mode"], t["secret"]), ("release", SECRET))               # the old secret only serves to release the missing one
        self.assertFalse(ha.conf()["enabled"])

    def test_release_a_node(self):
        calls = []
        with mock.patch.object(ha_admin, "call_agent", lambda s, n, m, p, b=None, timeout=0: calls.append((n.host, p)) or {}):
            r = ha_admin.release_node(self.cl, "10.0.1.1:8765")
        self.assertEqual(calls, [("10.0.1.1", "/release")])
        self.assertTrue(r["ok"])
        self.assertIsNone(self.cl.reg.get("10.0.1.1:8765"))
        with self.assertRaises(ValueError):
            ha_admin.release_node(self.cl, "does-not-exist")
        loop = self.cl.reg.add("127.0.0.1", 8765)
        with self.assertRaises(ValueError):
            ha_admin.release_node(self.cl, loop.id)                                   # the machine's own agent is not released

    def test_clock_skew_warning_for_nodes_and_members(self):
        act = self._grupo()
        now_ts = time.time()
        n1, n2 = self.cl.reg.get("10.0.1.1:8765"), self.cl.reg.get("10.0.1.2:8765")
        n1.last_seen = n2.last_seen = now_ts
        n1.info["telemetry"] = {"t": now_ts + 3}                                      # 3 s: normal
        n2.info["telemetry"] = {"t": now_ts - 45}                                     # 45 s ago: signatures are about to fail
        with mock.patch.object(act, "remote_nodes", return_value=[n1, n2]):
            self.assertEqual(act.clock_nodes(), {"uid-2": -45.0})
        self.assertEqual(act.CLOCK_WARN, 20.0)
        clock = {"t": now_ts + 120}
        with mock.patch.object(ha, "peer_request", lambda s, u, m, p, b=None, timeout=0, raw=False: dict({"role": "standby", "version": "x"}, **clock)):
            rows = {m["name"]: m for m in act.members()}
        self.assertGreater(rows["B"]["skew"], 100)                                   # member "B" is 2 minutes ahead
        self.assertTrue(rows["A"].get("self"))

    def test_nodes_pending_to_learn_the_list(self):
        act = self._grupo()
        for n in self.cl.reg.all():
            n.info.update(ha_gen=3, cluster_id=ha.cluster_id(SECRET))
        self.cl.reg.get("10.0.1.2:8765").info["ha_gen"] = 2                          # has not received the latest list
        with mock.patch.object(act, "remote_nodes", return_value=self.cl.reg.all()):
            self.assertEqual(act.pending_nodes(), ["uid-2"])
            self.assertEqual(act.legacy_nodes(), [])
            del self.cl.reg.get("10.0.1.1:8765").info["ha_gen"]                     # an old node does not even report a generation
            self.assertEqual(act.legacy_nodes(), ["uid-1"])
            self.assertEqual(act.pending_nodes(), ["uid-2"])                          # and it is not confused with "has not received the list yet"

class Maintenance(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        config.save({"version": "x", "role": "orchestrator", "secret": SECRET})
        c = dict(ha.DEFAULTS, **ha.new_identity("A", 1, "http://10.0.0.1:8080"))
        c["cluster_name"] = "Casa"
        c["gen"] = 3
        c["peers"] = [{"id": "b", "name": "B", "url": "http://10.0.0.2:8080", "host": "10.0.0.2", "port": 8080, "beacon_port": 50999, "priority": 2},
                      {"id": "c", "name": "C", "url": "http://10.0.0.3:8080", "host": "10.0.0.3", "port": 8080, "beacon_port": 50999, "priority": 3}]
        ha.save_conf(c)
        self.act = ha.HAActive(types.SimpleNamespace(shutdown=mock.Mock(), inventory=lambda: [], event=lambda *a, **k: None), Registry(SECRET), SECRET)

    def test_marking_a_standby_bumps_the_generation_and_excludes_it_from_takeover(self):
        self.act.set_maintenance("b", True)
        self.assertEqual(ha.conf()["gen"], 4)
        self.assertTrue(next(m for m in ha.group(ha.conf()) if m["id"] == "b")["maintenance"])
        with mock.patch.object(ha, "peer_request", lambda s, u, m, p, b=None, timeout=0, raw=False: {"role": "standby"}):
            self.assertEqual(self.act.best_standby()["id"], "c")                     # B (priority 2) is skipped: moves on to C
            self.assertIsNone(self.act.best_standby("b"))                              # and control cannot be handed to it on purpose
        with self.assertRaises(ValueError):
            self.act.stepdown("b")
        self.act.set_maintenance("b", False)
        with mock.patch.object(ha, "peer_request", lambda s, u, m, p, b=None, timeout=0, raw=False: {"role": "standby"}):
            self.assertEqual(self.act.best_standby()["id"], "b")
        with self.assertRaises(ValueError):
            self.act.set_maintenance("zz", True)

    def test_the_active_only_enters_maintenance_if_there_is_another_standby(self):
        with mock.patch.object(ha, "peer_request", side_effect=AgentError(0, "down")):
            with self.assertRaises(ValueError) as e:
                self.act.set_maintenance(ha.conf()["id"], True)
        self.assertIn("no other standby", str(e.exception))
        self.assertFalse(ha.conf()["maintenance"])
        with mock.patch.object(ha, "peer_request", lambda s, u, m, p, b=None, timeout=0, raw=False: {"role": "standby"}):
            out = self.act.set_maintenance(ha.conf()["id"], True)
        self.assertTrue(out["handover"])
        self.assertTrue(ha.conf()["maintenance"])

    def test_a_standby_in_maintenance_never_takes_control(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        c.update(maintenance=True, peers=[{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1}])
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        st.nodes = [{"host": "10.0.1.1", "port": 8765}]
        st.last_active = time.monotonic() - 600                                           # the active one has shown no signs of life for ten minutes
        with mock.patch.object(st, "poll", return_value=None), mock.patch.object(st, "try_takeover") as tk:
            st.tick()
        tk.assert_not_called()
        self.assertEqual(st.takeover({})[0], 409)                                     # not even on an explicit request
        self.assertIn("maintenance", st.state)
        self.assertTrue(st.status()["maintenance"])
        # starting alone (all the others down) it does not take over either
        with mock.patch.object(ha, "peer_request", side_effect=AgentError(0, "down")):
            self.assertEqual(ha.decide_role(SECRET, sleep=lambda s: None, now=iter([0, 100]).__next__), "standby")

    def test_the_handover_carries_the_current_list_to_the_chosen_standby(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        c["peers"] = [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1},
                      {"id": "c", "name": "C", "url": "http://10.0.0.3:8080", "host": "10.0.0.3", "port": 8080, "beacon_port": 50999, "priority": 3, "maintenance": True}]
        c["gen"] = 4
        ha.save_conf(c)
        st = ha.Standby(SECRET)                                                      # B knows C as "in maintenance" (list from a few seconds ago)
        fresh = [dict(c["peers"][0]), dict(ha.member(c)), dict(c["peers"][1], maintenance=False)]                   # the active one has just taken C out
        self.assertEqual(st.takeover({"group": fresh, "gen": 5, "cluster_name": "Casa"})[0], 200)
        self.assertFalse(next(p for p in ha.conf()["peers"] if p["id"] == "c").get("maintenance"))
        self.assertEqual(ha.conf()["gen"], 5)
        self.assertTrue(st.requested)

    def test_the_standby_adopts_the_switch_set_by_the_active(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        grp = [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1},
               dict(ha.member(c), maintenance=True)]
        st.merge_group(grp, gen=5)
        self.assertTrue(ha.conf()["maintenance"])
        st.merge_group([grp[0], dict(ha.member(c), maintenance=False)], gen=6)
        self.assertFalse(ha.conf()["maintenance"])

    def test_those_in_maintenance_do_not_count_for_the_staggering(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("C", 3, "http://10.0.0.3:8080"))
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        now = time.monotonic()
        st.alive = {"b": ({"role": "standby", "priority": 2, "maintenance": True}, now), "x": ({"role": "standby", "priority": 1}, now)}
        self.assertEqual(st.rank_delay(), ha.PRIORITY_DELAY)                          # it only waits for X, not for B in maintenance

class BlindActive(unittest.TestCase):
    """The active one answers but has no node leased (no network towards them): the standby that does reach them must relieve it."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        config.save({"version": "x", "role": "orchestrator", "secret": SECRET})
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        c["peers"] = [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1}]
        ha.save_conf(c)
        self.st = ha.Standby(SECRET)
        self.nodes = [{"host": "10.0.1.1", "port": 8765}]

    def state(self, held=0, up=100, nodes=True):
        return {"role": "active", "id": "a", "name": "A", "nodes": self.nodes if nodes else [], "held": held, "up_s": up, "group": [], "gen": 0}

    def test_waits_the_time_and_takes_control_if_it_reaches_them(self):
        now = 1000.0
        with mock.patch.object(self.st, "try_takeover", return_value=True) as tk:
            self.assertFalse(self.st.watch_blind(self.state(), now))                              # empieza a vigilar
            self.assertFalse(self.st.watch_blind(self.state(), now + 20))                           # not yet
            tk.assert_not_called()
            limit = self.st.c["failover_s"] + self.st.c["lease_ttl"]
            self.assertTrue(self.st.watch_blind(self.state(), now + limit + 1))                    # yes: the leases have expired
            tk.assert_called_once()

    def test_a_healthy_or_just_started_active_or_one_without_nodes_is_left_alone(self):
        with mock.patch.object(self.st, "try_takeover") as tk:
            for est in (self.state(held=2), self.state(up=5), self.state(nodes=False)):
                self.st.blind_since = None
                self.assertFalse(self.st.watch_blind(est, 0.0))
                self.assertFalse(self.st.watch_blind(est, 10000.0))
            tk.assert_not_called()

    def test_if_it_recovers_the_wait_restarts(self):
        with mock.patch.object(self.st, "try_takeover") as tk:
            self.st.watch_blind(self.state(), 0.0)
            self.st.watch_blind(self.state(held=1), 10.0)                                           # it controls a node again
            self.assertIsNone(self.st.blind_since)
            self.st.watch_blind(self.state(), 11.0)
            self.assertFalse(self.st.watch_blind(self.state(), 30.0))                              # the count started over at 11 s
            tk.assert_not_called()

    def test_the_agents_of_the_orchestrators_themselves_do_not_count_as_nodes(self):
        """vW and wlab11 are orchestrator and node at once: the active one still reaching those agents does not make it "sighted"."""
        nodes = [{"host": "10.0.0.1", "port": 8765}, {"host": "10.0.0.2", "port": 8765}, {"host": "10.0.1.1", "port": 8765}]       # 2 members + 1 pure node
        blind = dict(self.state(), nodes=nodes, held=1, held_hosts=["10.0.0.1"])
        with mock.patch.object(self.st, "try_takeover", return_value=True) as tk:
            self.st.watch_blind(blind, 0.0)
            self.assertTrue(self.st.watch_blind(blind, 100.0))                                                              # it only reaches a member's agent: blind
            sighted = dict(blind, held=2, held_hosts=["10.0.0.1", "10.0.1.1"])
            self.st.blind_since = None
            tk.reset_mock()
            self.st.watch_blind(sighted, 0.0)
            self.assertFalse(self.st.watch_blind(sighted, 100.0))                                                           # it reaches the pure node: healthy
            tk.assert_not_called()
        # a cluster made only of "both" machines (no pure nodes) is never considered blind
        only_both = dict(self.state(), nodes=nodes[:2], held=0, held_hosts=[])
        with mock.patch.object(self.st, "try_takeover") as tk2:
            self.st.blind_since = None
            self.st.watch_blind(only_both, 0.0)
            self.assertFalse(self.st.watch_blind(only_both, 1000.0))
            tk2.assert_not_called()

    def test_a_wall_clock_jump_neither_causes_nor_delays_a_takeover(self):
        """Standby deadlines use the monotonic clock: moving the wall clock by an hour does not change when the active one is considered down."""
        self.st.last_active = time.monotonic()
        with mock.patch.object(ha.time, "time", return_value=time.time() + 3600), mock.patch.object(self.st, "poll", return_value=None), \
                mock.patch.object(self.st, "try_takeover") as tk:
            self.st.tick()
        tk.assert_not_called()                                                                # the active one was seen a moment ago: no takeover
        self.st.last_active = time.monotonic() - 600
        with mock.patch.object(ha.time, "time", return_value=time.time() - 3600), mock.patch.object(self.st, "poll", return_value=None), \
                mock.patch.object(self.st, "try_takeover") as tk:
            self.st.tick()
        tk.assert_called_once()                                                               # and if it has not been seen for ten minutes, it tries even if the wall clock goes back

    def test_in_maintenance_does_not_relieve(self):
        c = ha.conf()
        c["maintenance"] = True
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        with mock.patch.object(st, "try_takeover") as tk:
            st.watch_blind(self.state(), 0.0)
            self.assertFalse(st.watch_blind(self.state(), 10000.0))
            tk.assert_not_called()



if __name__ == "__main__":
    unittest.main()

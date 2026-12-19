# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""0.49.0: high availability. Nodes grant their control (lease) to ONE orchestrator at a time; a standby takes it if the active one goes down."""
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
from dllm import agent as A, config, ha, orch_base  # noqa: E402
from dllm.orch_base import AgentError, Node, Registry  # noqa: E402

SECRET = "test-secret-123456789012345"


def fake_agent(ha_enabled=False, allow=("10.0.0.1", "127.0.0.1")):
    a = types.SimpleNamespace(lock=threading.Lock(), lease={"holder": None, "epoch": 0, "until": 0.0, "ip": None},
                              ha={"enabled": ha_enabled, "peers": []}, allow=set(allow), announce=["10.0.0.1:50999"], beacon_port=50999,
                              config_file="x", a=types.SimpleNamespace(restrict_pair=True))
    for name in ("lease_view", "lease_call", "control_ok", "set_ha_peers"):
        setattr(a, name, types.MethodType(getattr(A.Agent, name), a))
    a.sync_firewall = mock.Mock()
    a.LEASE_MIN, a.LEASE_MAX = A.Agent.LEASE_MIN, A.Agent.LEASE_MAX
    return a


class Lease(unittest.TestCase):
    def test_only_one_holder_at_a_time(self):
        a = fake_agent()
        self.assertEqual(a.lease_call({"action": "acquire", "holder": "A"}, "10.0.0.1")["epoch"], 1)
        with self.assertRaises(A.LeaseHeld) as e:
            a.lease_call({"action": "acquire", "holder": "B"}, "10.0.0.2")
        self.assertEqual(e.exception.view["holder"], "A")
        self.assertEqual(a.lease_call({"action": "acquire", "holder": "A"}, "10.0.0.1")["epoch"], 1)      # the same holder renews without changing epoch

    def test_expires_and_another_takes_it_with_a_new_epoch(self):
        a = fake_agent()
        a.lease_call({"action": "acquire", "holder": "A", "ttl": 3}, "10.0.0.1")
        with mock.patch.object(A.time, "monotonic", return_value=time.monotonic() + 10):
            r = a.lease_call({"action": "acquire", "holder": "B"}, "10.0.0.2")
        self.assertEqual((r["holder"], r["epoch"]), ("B", 2))

    def test_a_wall_clock_jump_neither_lengthens_nor_shortens_the_lease(self):
        """Regression: a node whose clock jumps backwards (NTP when a VM starts) would keep the lease of a dead active one for that whole time."""
        a = fake_agent()
        a.lease_call({"action": "acquire", "holder": "A", "ttl": 5}, "10.0.0.1")
        with mock.patch.object(A.time, "time", return_value=time.time() - 3600):               # the clock goes back one hour
            with mock.patch.object(A.time, "monotonic", return_value=time.monotonic() + 8):    # but 8 real seconds passed
                self.assertEqual(a.lease_call({"action": "acquire", "holder": "B"}, "10.0.0.2")["holder"], "B")   # it expired on time: B can take over
        a.lease_call({"action": "acquire", "holder": "B", "ttl": 15}, "10.0.0.2")
        with mock.patch.object(A.time, "time", return_value=time.time() + 7200):               # the clock jumps forward two hours at once
            self.assertEqual(a.lease_view()["holder"], "B")                                    # the lease is still valid: it does not expire early

    def test_only_the_holder_can_release(self):
        a = fake_agent()
        a.lease_call({"action": "acquire", "holder": "A"}, "10.0.0.1")
        self.assertFalse(a.lease_call({"action": "release", "holder": "B"}, "10.0.0.2")["released"])
        self.assertTrue(a.lease_call({"action": "release", "holder": "A"}, "10.0.0.1")["released"])
        self.assertEqual(a.lease_call({"action": "acquire", "holder": "B"}, "10.0.0.2")["holder"], "B")

    def test_invalid_requests(self):
        a = fake_agent()
        for bad in ({}, {"action": "acquire"}, {"action": "steal", "holder": "A"}, {"action": "acquire", "holder": "A", "ttl": "x"}):
            with self.assertRaises(ValueError):
                a.lease_call(bad, "10.0.0.1")

    def test_without_high_availability_anyone_commands_with_it_only_the_holder(self):
        a = fake_agent(ha_enabled=False)
        self.assertTrue(a.control_ok(None))
        b = fake_agent(ha_enabled=True)
        self.assertFalse(b.control_ok("A"))                       # nobody has the lease
        b.lease_call({"action": "acquire", "holder": "A"}, "10.0.0.1")
        self.assertTrue(b.control_ok("A"))
        self.assertFalse(b.control_ok("B"))
        self.assertFalse(b.control_ok(None))
        self.assertTrue(b.control_ok(None, "127.0.0.1"))          # the orchestrator on this same machine commands its own agent
        self.assertFalse(b.control_ok("B", "10.0.0.9"))

    def test_the_orchestrator_list_is_accepted_announced_and_saved(self):
        a = fake_agent()
        saved = {}
        with mock.patch.object(config, "load", return_value={}), mock.patch.object(config, "save", side_effect=saved.update):
            r = a.set_ha_peers({"peers": [{"id": "A", "host": "10.0.0.1", "beacon_port": 50999}, {"id": "B", "host": "10.0.0.9", "beacon_port": 51000}]})
        self.assertEqual(sorted(a.allow), ["10.0.0.1", "10.0.0.9", "127.0.0.1"])
        self.assertEqual(sorted(a.announce), ["10.0.0.1:50999", "10.0.0.9:51000"])
        self.assertTrue(a.ha["enabled"])
        self.assertTrue(saved["agent"]["ha"]["enabled"])
        self.assertEqual(r["peers"], 2)
        with self.assertRaises(ValueError):
            a.set_ha_peers({"peers": [{"id": "X", "host": "10.0.0.5; rm -rf /"}]})
        a.sync_firewall.assert_called()                                        # the firewall is extended to the new orchestrators

    def test_when_the_group_dissolves_the_node_forgets_those_that_leave(self):
        a = fake_agent()
        with mock.patch.object(config, "load", return_value={}), mock.patch.object(config, "save"):
            a.set_ha_peers({"peers": [{"id": "A", "host": "10.0.0.1", "beacon_port": 50999}, {"id": "B", "host": "10.0.0.9", "beacon_port": 51000}]})
            a.set_ha_peers({"enabled": False, "peers": [{"id": "A", "host": "10.0.0.1", "beacon_port": 50999}]})
        self.assertFalse(a.ha["enabled"])
        self.assertEqual(sorted(a.allow), ["10.0.0.1", "127.0.0.1"])           # B can no longer command and the node is no longer announced to it
        self.assertEqual(a.announce, ["10.0.0.1:50999"])


class Conf(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)

    def test_group_sorted_by_priority_and_list_for_the_nodes(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        c["peers"] = [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1}]
        self.assertEqual([m["name"] for m in ha.group(c)], ["A", "B"])
        self.assertEqual([m["host"] for m in ha.nodes_payload(ha.group(c))], ["10.0.0.1", "10.0.0.2"])

    def test_register_and_remove_members_on_the_active_one(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("A", 1, "http://10.0.0.1:8080"))
        ha.save_conf(c)
        act = ha.HAActive.__new__(ha.HAActive)
        code, r = act.register({"id": "b1", "name": "B", "url": "http://10.0.0.2:8080", "priority": 2}, remove=False)
        self.assertEqual((code, [m["name"] for m in r["group"]]), (200, ["A", "B"]))
        self.assertEqual([p["id"] for p in ha.conf()["peers"]], ["b1"])
        code, r = act.register({"id": "b1"}, remove=True)
        self.assertEqual([m["name"] for m in r["group"]], ["A"])
        with self.assertRaises(ValueError):
            act.register({"id": c["id"], "url": "http://x"})                  # it does not register itself
        with self.assertRaises(ValueError):
            act.register({"id": "z", "url": "http://10.0.0.5; rm:8080"})

    def test_decide_role(self):
        self.assertEqual(ha.decide_role(SECRET), "off")
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        c["peers"] = [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1}]
        ha.save_conf(c)
        with mock.patch.object(ha, "peer_request", return_value={"role": "active"}):
            self.assertEqual(ha.decide_role(SECRET, sleep=lambda s: None), "standby")
        t = [0.0]
        with mock.patch.object(ha, "peer_request", side_effect=OSError("no response")):
            self.assertEqual(ha.decide_role(SECRET, sleep=lambda s: t.__setitem__(0, t[0] + 1), now=lambda: t[0]), "active")   # nobody else: it takes over after its wait
        with mock.patch.dict(os.environ, {ha.ENV_ROLE: "standby"}), mock.patch.object(ha, "peer_request", side_effect=OSError):
            self.assertEqual(ha.decide_role(SECRET), "standby")                                                            # role forced once
            self.assertNotIn(ha.ENV_ROLE, os.environ)


class Standby(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        c["peers"] = [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1},
                      {"id": "c", "name": "C", "url": "http://10.0.0.3:8080", "host": "10.0.0.3", "port": 8080, "beacon_port": 50999, "priority": 3}]
        ha.save_conf(c)
        self.st = ha.Standby(SECRET)
        self.st.nodes = [{"host": "10.0.1.1", "port": 8765}, {"host": "10.0.1.2", "port": 8765}]

    def test_staggered_by_priority(self):
        now = time.monotonic()
        self.assertEqual(self.st.rank_delay(), 0.0)
        self.st.alive = {"a": ({"role": "standby", "priority": 1}, now), "c": ({"role": "standby", "priority": 3}, now)}
        self.assertEqual(self.st.rank_delay(), ha.PRIORITY_DELAY)          # only the highest-priority one (lowest number) that is still alive counts
        self.st.alive["a"] = ({"role": "standby", "priority": 1}, now - 60)  # it has not answered for a minute: it no longer counts
        self.assertEqual(self.st.rank_delay(), 0.0)

    def test_takeover_all_nodes_or_none(self):
        calls = []

        def fake(secret, node, method, path, body=None, timeout=0):
            calls.append((node.host, body["action"]))
            if node.host == "10.0.1.2" and body["action"] == "acquire":
                raise AgentError(409, "busy")
            return {"ok": True}
        with mock.patch.object(ha, "call_agent", fake), mock.patch.object(self.st, "promote") as prom:
            self.assertFalse(self.st.try_takeover())
        self.assertFalse(prom.called)
        self.assertIn(("10.0.1.1", "release"), calls)                       # what it had obtained, it gives back
        # and it retries on the next cycle (the downed one's lease may not have expired yet), not after another full wait
        due = self.st.last_active + self.st.c["failover_s"] + self.st.rank_delay()
        self.assertLessEqual(due - time.monotonic(), self.st.c["tick_s"] + 0.5)

    def test_takeover_succeeds_if_all_are_obtained(self):
        with mock.patch.object(ha, "call_agent", return_value={"ok": True}), mock.patch.object(self.st, "promote") as prom:
            self.assertTrue(self.st.try_takeover())
        self.assertTrue(prom.called)

    def test_a_down_node_does_not_prevent_takeover_but_none_reachable_does(self):
        def fake(secret, node, method, path, body=None, timeout=0):
            if node.host == "10.0.1.2":
                raise OSError("down")
            return {"ok": True}
        with mock.patch.object(ha, "call_agent", fake), mock.patch.object(self.st, "promote") as prom:
            self.assertTrue(self.st.try_takeover())
        self.assertTrue(prom.called)
        with mock.patch.object(ha, "call_agent", side_effect=OSError("network")), mock.patch.object(self.st, "promote") as prom2:
            self.assertFalse(self.st.try_takeover())
        self.assertFalse(prom2.called)

    def test_watchdog_waits_the_time_and_then_tries(self):
        with mock.patch.object(ha, "peer_request", side_effect=OSError("down")), mock.patch.object(self.st, "try_takeover") as tk:
            self.st.last_active = time.monotonic()
            self.st.tick()
            self.assertFalse(tk.called)                                        # still within the deadline
            self.st.last_active = time.monotonic() - 60
            self.st.tick()
            self.assertTrue(tk.called)

    def test_visible_active_syncs_and_learns_the_group(self):
        st_active = {"role": "active", "id": "a", "name": "A", "nodes": [{"host": "10.0.1.9", "port": 8765}],
                     "group": [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1},
                               {"id": self.st.id, "name": "B", "url": "http://10.0.0.2:8080", "host": "10.0.0.2", "port": 8080, "beacon_port": 50999, "priority": 2},
                               {"id": "d", "name": "D", "url": "http://10.0.0.4:8080", "host": "10.0.0.4", "port": 8080, "beacon_port": 50999, "priority": 4}]}

        def fake(secret, url, method, path, body=None, timeout=0, raw=False):
            return b"copy" if raw else st_active
        with mock.patch.object(ha, "peer_request", fake):
            self.st.tick()
        self.assertEqual(self.st.nodes, [{"host": "10.0.1.9", "port": 8765}])
        self.assertEqual(self.st.snap_blob, b"copy")
        self.assertEqual(sorted(m["id"] for m in ha.conf()["peers"]), ["a", "d"])    # the peer list is updated (without itself)


class Active(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        ha.save_conf(dict(ha.DEFAULTS, **ha.new_identity("A", 1, "http://10.0.0.1:8080")))
        self.reg = Registry(SECRET)
        self.n1, self.n2 = self.reg.add("10.0.1.1", 8765), self.reg.add("10.0.1.2", 8765)
        for n in (self.n1, self.n2):
            n.last_seen = time.time()
        self.cl = types.SimpleNamespace(shutdown=mock.Mock(), inventory=lambda: [])
        self.act = ha.HAActive(self.cl, self.reg, SECRET)
        self.addCleanup(lambda: setattr(orch_base, "HOLDER", None))

    def test_renews_the_lease_and_gives_the_list_to_each_node_once(self):
        calls = []
        with mock.patch.object(ha, "call_agent", lambda s, n, m, p, body=None, timeout=0: calls.append((n.host, p)) or {"ok": True}):
            self.act.tick()
            self.act.tick()
        leases = [c for c in calls if c[1] == "/lease"]
        peers = [c for c in calls if c[1] == "/ha/peers"]
        self.assertEqual(len(leases), 4)                                       # every cycle
        self.assertEqual(len(peers), 2)                                        # the list, only once per node
        self.assertEqual(orch_base.HOLDER, self.act.id)                        # and every command to a node carries its identifier

    def test_local_nodes_are_not_part_of_it(self):
        self.reg.add("127.0.0.1", 8765).last_seen = time.time()
        self.assertEqual(sorted(n.host for n in self.act.remote_nodes()), ["10.0.1.1", "10.0.1.2"])

    def test_if_another_orchestrator_has_all_the_nodes_it_steps_aside(self):
        def fake(s, n, m, p, body=None, timeout=0):
            raise AgentError(409, "other")
        with mock.patch.object(ha, "call_agent", fake), mock.patch.object(ha.selfupdate, "restart") as rs:
            self.act.tick()
            self.assertFalse(rs.called)                                        # a single cycle is not enough
            self.act.tick()
        self.assertTrue(rs.called)
        self.assertEqual(os.environ.get(ha.ENV_ROLE), "standby")
        os.environ.pop(ha.ENV_ROLE, None)

    def test_if_it_loses_only_some_it_keeps_commanding(self):
        def fake(s, n, m, p, body=None, timeout=0):
            if n.host == "10.0.1.2" and p == "/lease":
                raise AgentError(409, "other")
            return {"ok": True}
        with mock.patch.object(ha, "call_agent", fake), mock.patch.object(ha.selfupdate, "restart") as rs:
            for _ in range(4):
                self.act.tick()
        self.assertFalse(rs.called)
        self.assertEqual((len(self.act.held), len(self.act.lost)), (1, 1))

    def test_the_leased_agent_of_another_orchestrator_does_not_keep_two_active_ones_for_ever(self):
        # B is a «both» machine of the group: its own agent is a node of this registry and is leased to this orchestrator, but B holds every real node
        c = ha.conf()
        c["peers"] = [{"id": "b", "name": "B", "url": "http://10.0.1.9:8080", "host": "10.0.1.9", "port": 8080, "beacon_port": 50999, "priority": 2}]
        ha.save_conf(c)
        self.reg.add("10.0.1.9", 8765).last_seen = time.time()

        def fake(s, n, m, p, body=None, timeout=0):
            if n.host in ("10.0.1.1", "10.0.1.2") and p == "/lease":
                raise AgentError(409, "the other orchestrator has it")
            return {"ok": True}
        with mock.patch.object(ha, "call_agent", fake), mock.patch.object(ha.selfupdate, "restart") as rs:
            self.act.tick()
            self.assertFalse(rs.called)
            self.act.tick()
        self.assertTrue(rs.called)                       # it steps aside although it still holds B's own agent
        os.environ.pop(ha.ENV_ROLE, None)

    def test_a_group_member_s_agent_lost_alone_does_not_make_it_step_aside(self):
        c = ha.conf()
        c["peers"] = [{"id": "b", "name": "B", "url": "http://10.0.1.9:8080", "host": "10.0.1.9", "port": 8080, "beacon_port": 50999, "priority": 2}]
        ha.save_conf(c)
        self.reg.add("10.0.1.9", 8765).last_seen = time.time()

        def fake(s, n, m, p, body=None, timeout=0):
            if n.host == "10.0.1.9" and p == "/lease":
                raise AgentError(409, "B has its own agent")
            return {"ok": True}
        with mock.patch.object(ha, "call_agent", fake), mock.patch.object(ha.selfupdate, "restart") as rs:
            for _ in range(4):
                self.act.tick()
        self.assertFalse(rs.called)                      # it still commands every real node

    def test_orderly_handover_releases_the_nodes_and_notifies_the_next_one(self):
        c = ha.conf()
        c["peers"] = [{"id": "b", "name": "B", "url": "http://10.0.0.2:8080", "host": "10.0.0.2", "port": 8080, "beacon_port": 50999, "priority": 2}]
        ha.save_conf(c)
        calls = []
        with mock.patch.object(ha, "call_agent", lambda s, n, m, p, body=None, timeout=0: calls.append(("node", n.host, body)) or {}), \
                mock.patch.object(ha, "peer_request", lambda s, url, m, p, body=None, timeout=0, raw=False: calls.append(("peer", p)) or ({"role": "standby"} if p.endswith("status") else {})):
            self.assertEqual(self.act.hand_over(), "B")
        self.assertEqual([c[0] for c in calls].count("node"), 2)
        self.assertTrue(all(c[2]["action"] == "release" for c in calls if c[0] == "node"))
        self.assertIn(("peer", "/api/ha/peer/takeover"), calls)
        self.assertLess([i for i, c in enumerate(calls) if c[0] == "node"][-1], calls.index(("peer", "/api/ha/peer/takeover")))   # first it releases, then it notifies


class PeerRoutes(unittest.TestCase):
    def test_signed_request_is_verified_and_a_tampered_one_is_not(self):
        h = orch_base._headers(SECRET, "GET", "/api/ha/peer/status", b"")
        self.assertTrue(ha.verify_peer(SECRET, "GET", "/api/ha/peer/status", h, b""))
        self.assertFalse(ha.verify_peer("another-secret-123456789012345678", "GET", "/api/ha/peer/status", h, b""))
        self.assertFalse(ha.verify_peer(SECRET, "GET", "/api/ha/peer/snapshot", h, b""))

    def test_routes(self):
        ctx = types.SimpleNamespace(status=lambda: {"role": "x"}, snapshot=lambda: (200, b"z"), takeover=lambda: (200, {"ok": True}),
                                    stepdown=lambda to=None: (409, {}), register=lambda m, remove=False: (200, {"ok": True, "remove": remove}))
        self.assertEqual(ha.peer_route(ctx, "GET", "/api/ha/peer/status", b""), (200, {"role": "x"}))
        self.assertEqual(ha.peer_route(ctx, "GET", "/api/ha/peer/snapshot", b""), (200, b"z"))
        self.assertEqual(ha.peer_route(ctx, "POST", "/api/ha/peer/unregister", b'{"id":"b"}'), (200, {"ok": True, "remove": True}))
        self.assertEqual(ha.peer_route(ctx, "GET", "/api/ha/peer/nothing", b"")[0], 404)


class BothMachineAgent(unittest.TestCase):
    """The agent of an orchestrator + node machine must be reachable by the other orchestrators of its HA cluster."""

    def cfg(self, **kw):
        h = {"enabled": True, "gen": 4, "cluster_id": "abc", "cluster_name": "Lab",
             "peers": [{"id": "p1", "name": "wlab11", "host": "192.168.1.222", "beacon_port": 50999},
                       {"id": "p2", "name": "vW", "host": "192.168.1.154"}]}
        h.update(kw)
        return {"role": "both", "ha": h}

    def test_peers_are_accepted_announced_to_and_leases_are_required(self):
        from dllm import agent
        ha, ips, ann = agent.ha_from_config(self.cfg(), 50999)
        self.assertEqual(ips, {"192.168.1.222", "192.168.1.154"})
        self.assertEqual(ann, ["192.168.1.222:50999", "192.168.1.154:50999"])
        self.assertEqual((ha["enabled"], ha["gen"], ha["cluster_id"]), (True, 4, "abc"))

    def test_it_does_not_apply_to_other_roles_or_without_a_cluster(self):
        from dllm import agent
        self.assertIsNone(agent.ha_from_config(dict(self.cfg(), role="node"), 50999))
        self.assertIsNone(agent.ha_from_config(self.cfg(enabled=False), 50999))
        self.assertIsNone(agent.ha_from_config(self.cfg(peers=[]), 50999))
        self.assertIsNone(agent.ha_from_config({"role": "both"}, 50999))


if __name__ == "__main__":
    unittest.main()

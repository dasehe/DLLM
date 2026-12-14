# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""0.49.0: high-availability wizard (single-use invitation, join, group management)."""
import base64
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import backup, config, ha, ha_admin  # noqa: E402
from dllm.orch_base import AgentError, Registry  # noqa: E402

SECRET = "test-secret-123456789012345"


class Invitation(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.cur = self.home
        p = mock.patch.object(config, "home", side_effect=lambda: self.cur)
        p.start()
        self.addCleanup(p.stop)
        config.save({"version": "x", "role": "orchestrator", "secret": SECRET, "orchestrator": {"port": 8080, "min_mbps": 500}, "agent": {"device": "Vulkan1"}})
        ha.save_conf(dict(ha.DEFAULTS, **ha.new_identity("A", 1, "http://10.0.0.1:8080")))
        self.cl = types.SimpleNamespace(shutdown=mock.Mock(), inventory=lambda: [])
        self.act = ha.HAActive(self.cl, Registry(SECRET), SECRET)
        p2 = mock.patch.object(ha_admin, "probe_orchestrator", return_value={"dllm": True})   # the second orchestrator "exists" and is free
        self.probe = p2.start()
        self.addCleanup(p2.stop)

    def request(self, token, member, nonce="n0nce", bad=False):
        req = {"tid": ha._tid(token), "nonce": nonce, "member": member}
        req["mac"] = ha._mac(token + ("x" if bad else ""), "join", nonce, json.dumps(member, sort_keys=True))
        return json.dumps(req).encode()

    def member(self, name="B", prio=2):
        return ha.member(dict(ha.DEFAULTS, **ha.new_identity(name, prio, "http://10.0.0.2:8080")))

    def test_code_round_trip_and_rejections(self):
        code = ha.encode_code("http://10.0.0.1:8080", "t" * 32)
        self.assertEqual(ha.decode_code(" " + code + "\n"), ("http://10.0.0.1:8080", "t" * 32))
        for bad in ("", "hello", ha.CODE_PREFIX + "###", ha.CODE_PREFIX + base64.urlsafe_b64encode(b'{"u":"ftp://x","t":"t"}').decode()):
            with self.assertRaises(ValueError):
                ha.decode_code(bad)

    def test_joins_only_once_and_the_result_opens_with_the_derived_key(self):
        token = ha.decode_code(self.act.invite()["code"])[1]
        m = self.member()
        code, r = self.act.join_accept(self.request(token, m))
        self.assertEqual(code, 200)
        self.assertEqual([x["name"] for x in r["group"]], ["A", "B"])
        self.assertEqual(ha.conf()["peers"], [])                                 # not a member yet: it still has to confirm it finished
        self.assertEqual(self.act.confirm_join(m["id"])[0], 200)
        self.assertEqual([p["name"] for p in ha.conf()["peers"]], ["B"])
        self.assertEqual(self.act.confirm_join(m["id"])[0], 409)                 # and only once
        _man, files = backup.open_backup(base64.b64decode(r["backup"]), ha._mac(token, "key", "n0nce"))
        self.assertIn(SECRET, files["config.json"].decode())
        code, r = self.act.join_accept(self.request(token, self.member("C", 3), nonce="other"))   # the same invitation is not valid twice
        self.assertEqual(code, 403)

    def test_wrong_mac_expired_and_attempt_limit(self):
        token = ha.decode_code(self.act.invite()["code"])[1]
        self.assertEqual(self.act.join_accept(self.request(token, self.member(), bad=True))[0], 403)
        self.assertEqual(self.act.join_accept(b"garbage")[0], 403)
        with mock.patch.object(ha.time, "time", return_value=time.time() + ha.INVITE_TTL + 5):
            self.assertEqual(self.act.join_accept(self.request(token, self.member()))[0], 403)
        for _ in range(5):
            self.act.join_accept(b"{}")
        t2 = ha.decode_code(self.act.invite()["code"])[1]
        self.assertEqual(self.act.join_accept(self.request(t2, self.member()))[0], 429)          # blocked even if it got it right now

    def test_taken_priority_moves_to_the_next_free_slot(self):
        t = ha.decode_code(self.act.invite()["code"])[1]
        mb = self.member("B", 2)
        self.act.join_accept(self.request(t, mb))
        self.act.confirm_join(mb["id"])
        t = ha.decode_code(self.act.invite()["code"])[1]
        code, r = self.act.join_accept(self.request(t, self.member("C", 2), nonce="c"))
        self.assertEqual({m["name"]: m["priority"] for m in r["group"]}, {"A": 1, "B": 2, "C": 3})

    def test_join_end_to_end_without_network(self):
        """join_group against join_route with a simulated connection: the copy replaces the configuration and the identity is saved."""
        home_b = Path(tempfile.mkdtemp())
        self.cur = home_b
        config.save({"version": "x", "role": "both", "secret": "another-old-secret-123456789", "orchestrator": {"port": 8081},
                     "agent": {"device": "CUDA0", "mem_gb": 12}})
        self.cur = self.home
        code = self.act.invite()["code"]

        class Conn:
            def __init__(s, *a, **k):
                pass

            def request(s, method, path, body=None, headers=None):
                mine, outer.cur = outer.cur, outer.home                       # the active one reads ITS folder
                try:
                    if path.endswith("/joined"):
                        s.out = ha.peer_route(outer.act, "POST", path, body)      # (the API already verifies the signature)
                    else:
                        s.out = ha.join_route(outer.act, body)
                finally:
                    outer.cur = mine

            def getresponse(s):
                return types.SimpleNamespace(status=s.out[0], read=lambda: json.dumps(s.out[1]).encode())

            def close(s):
                pass
        outer = self
        self.cur = home_b
        with mock.patch.object(ha.http.client, "HTTPConnection", Conn):
            me = ha.join_group(code, "B", 2, "http://10.0.0.2:8080", 8080)
        self.assertEqual(config.load()["secret"], SECRET)                       # it already belongs to the cluster
        mine = config.load()
        self.assertEqual(mine["orchestrator"]["port"], 8081)                    # own port; the rest of the orchestrator's settings come from the active one
        self.assertEqual(mine["agent"], {"device": "CUDA0", "mem_gb": 12})      # this machine's agent is not overwritten with the active one's
        self.assertEqual(ha.conf()["id"], me["id"])
        self.assertEqual([p["name"] for p in ha.conf()["peers"]], ["A"])
        self.assertTrue(list((home_b / "backups").glob("*")), "a copy of the previous state was saved")
        with self.assertRaises(ValueError):                                     # it is already in a group
            ha.join_group(code, "B", 2)

    def test_the_copy_carries_the_secret_in_use_even_if_it_is_not_in_config_json(self):
        (self.home / "config.json").write_text(json.dumps({"version": "x", "role": "orchestrator"}))      # the active one runs with --secret
        blob = backup.build(self.home, [], "x", "h", False, "backup-key", config_extra={"secret": SECRET})
        _m, files = backup.open_backup(blob, "backup-key")
        self.assertEqual(json.loads(files["config.json"])["secret"], SECRET)

    def test_if_the_active_one_does_not_confirm_the_join_the_new_one_is_not_left_half_done(self):
        home_b = Path(tempfile.mkdtemp())
        code = self.act.invite()["code"]
        outer = self

        class Conn:
            def __init__(s, *a, **k):
                pass

            def request(s, method, path, body=None, headers=None):
                mine, outer.cur = outer.cur, outer.home
                try:
                    s.out = (409, {"error": "expired"}) if path.endswith("/joined") else ha.join_route(outer.act, body)
                finally:
                    outer.cur = mine

            def getresponse(s):
                return types.SimpleNamespace(status=s.out[0], read=lambda: json.dumps(s.out[1]).encode())

            def close(s):
                pass
        self.cur = home_b
        config.save({"version": "x", "role": "orchestrator", "secret": "another-old-secret-123456789"})
        with mock.patch.object(ha.http.client, "HTTPConnection", Conn):
            with self.assertRaises(ValueError) as e:
                ha.join_group(code, "B", 2, "http://10.0.0.2:8080", 8080)
        self.assertIn("did not confirm the join", str(e.exception))
        self.assertFalse(ha.conf()["enabled"])
        self.assertEqual(ha.conf()["peers"], [])

    def test_a_401_between_orchestrators_suggests_checking_the_secret(self):
        class R:
            status = 401

            def read(s):
                return b'{"error": "invalid signature"}'

            def getheader(s, n, d=None):
                return d

        conn = mock.Mock()
        conn.getresponse.return_value = R()
        with mock.patch.object(ha.http.client, "HTTPConnection", return_value=conn):
            with self.assertRaises(AgentError) as e:
                ha.peer_request(SECRET, "http://10.0.0.1:8080", "GET", "/api/ha/peer/status")
        self.assertIn("secret", str(e.exception))

    def test_a_copy_does_not_clone_the_ha_identity_on_a_machine_without_configuration(self):
        from dllm import backup
        imported = {"secret": "s", "role": "orchestrator", "ha": {"enabled": True, "id": "from-the-active", "peers": [{"id": "x"}]}}
        self.assertNotIn("ha", backup.merge_config(imported, None))
        self.assertNotIn("ha", backup.merge_config(imported, {}))
        local = {"secret": "o", "ha": {"enabled": True, "id": "mine"}}
        self.assertEqual(backup.merge_config(imported, local)["ha"]["id"], "mine")                 # and its own is kept

    def test_refused_connection_gives_a_clear_message(self):
        self.cur = Path(tempfile.mkdtemp())                                       # an orchestrator without a group
        config.save({"version": "x", "role": "orchestrator", "secret": SECRET})
        code = ha.encode_code("http://127.0.0.1:9", "t" * 32)
        with self.assertRaises(ValueError) as e:
            ha.join_group(code, "B", 2, "http://10.0.0.2:8080", 8080, timeout=1)
        self.assertIn("could not connect", str(e.exception))


class Management(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        p = mock.patch.object(config, "home", return_value=self.home)
        p.start()
        self.addCleanup(p.stop)
        config.save({"version": "x", "role": "orchestrator", "secret": SECRET})
        c = dict(ha.DEFAULTS, **ha.new_identity("A", 1, "http://10.0.0.1:8080"))
        c["peers"] = [{"id": "b", "name": "B", "url": "http://10.0.0.2:8080", "host": "10.0.0.2", "port": 8080, "beacon_port": 50999, "priority": 2},
                      {"id": "c", "name": "C", "url": "http://10.0.0.3:8080", "host": "10.0.0.3", "port": 8080, "beacon_port": 50999, "priority": 3}]
        ha.save_conf(c)
        self.act = ha.HAActive(types.SimpleNamespace(shutdown=mock.Mock(), inventory=lambda: []), Registry(SECRET), SECRET)

    def test_members_with_their_state_and_the_down_ones(self):
        def fake(secret, url, method, path, body=None, timeout=0, raw=False):
            if "10.0.0.3" in url:
                raise AgentError(0, "down")
            return {"role": "standby", "version": "0.49.0", "synced": True, "state": "synced"}
        with mock.patch.object(ha, "peer_request", fake):
            ms = self.act.members()
        self.assertEqual([(m["name"], m["role"]) for m in ms], [("A", "active"), ("B", "standby"), ("C", "down")])
        self.assertTrue(ms[0]["self"] and not ms[1]["self"])

    def test_unique_priority_and_with_limits(self):
        self.assertEqual([m["name"] for m in self.act.set_priority("c", 2.0 and 4)], ["A", "B", "C"])
        with self.assertRaises(ValueError):
            self.act.set_priority("c", 2)                                       # B already has it
        with self.assertRaises(ValueError):
            self.act.set_priority("c", 100)
        with self.assertRaises(ValueError):
            self.act.set_priority("zz", 5)
        self.act.set_priority(ha.conf()["id"], 9)                                # its own too
        self.assertEqual(ha.conf()["priority"], 9)

    def test_removing_notifies_the_member_and_removes_it_even_if_it_is_down(self):
        calls = []
        def fake(secret, url, method, path, body=None, timeout=0, raw=False):
            calls.append((url, path))
            if "10.0.0.3" in url:
                raise AgentError(0, "down")
            return {}
        with mock.patch.object(ha, "peer_request", fake), mock.patch.object(ha_admin, "dissolve") as dis, mock.patch.object(ha, "restart_soon_as") as rs:
            self.act.remove_member("b")
            self.assertFalse(dis.called)                                         # two still remain
            g = self.act.remove_member("c")
        self.assertEqual([m["name"] for m in g], ["A"])
        self.assertTrue(dis.called)                                              # with only one, the cluster dissolves
        rs.assert_called_once()
        self.assertEqual(len(calls), 2)
        with self.assertRaises(ValueError):
            self.act.remove_member(ha.conf()["id"])                              # the active one does not remove itself

    def test_handover_to_a_specific_member(self):
        with self.assertRaises(ValueError):
            self.act.stepdown("nonexistent")
        with mock.patch.object(ha, "peer_request", lambda s, u, m, p, b=None, timeout=0, raw=False: {"role": "standby"}):
            self.assertEqual(self.act.best_standby("c")["id"], "c")
            self.assertEqual(self.act.best_standby()["id"], "b")                 # no target: the one with the highest priority

    def test_disabling_releases_nodes_peers_and_configuration(self):
        n = self.act.reg.add("10.0.1.1", 8765)
        n.last_seen = time.time()
        seen = []
        with mock.patch.object(ha, "call_agent", lambda s, nd, m, p, body=None, timeout=0: seen.append((p, body)) or {}), \
                mock.patch.object(ha, "peer_request", lambda *a, **k: {}):
            self.act.disable()
        self.assertEqual(seen[0][0], "/ha/peers")
        self.assertFalse(seen[0][1]["enabled"])
        self.assertEqual([p["host"] for p in seen[0][1]["peers"]], ["10.0.0.1"])           # the node keeps only the one that dissolves
        self.assertEqual(seen[1][0], "/lease")
        self.assertFalse(ha.conf()["enabled"])
        self.assertEqual(ha.conf()["peers"], [])

    def test_the_standby_adopts_the_name_and_priority_the_active_one_decides(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        c["peers"] = [{"id": "a", "name": "A", "url": "http://10.0.0.1:8080", "host": "10.0.0.1", "port": 8080, "beacon_port": 50999, "priority": 1}]
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        grp = [dict(c["peers"][0], name="Main"), dict(ha.member(c), priority=5)]
        st.merge_group(grp)
        self.assertEqual(ha.conf()["priority"], 5)
        self.assertEqual(ha.conf()["peers"][0]["name"], "Main")

    def test_the_backup_that_takes_over_remembers_the_active_ones_nodes(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        ha.save_conf(c)
        (self.home / "nodes_added.json").write_text(json.dumps([{"host": "10.0.1.1", "port": 8765}]))
        st = ha.Standby(SECRET)
        st.nodes = [{"host": "10.0.1.1", "port": 8765}, {"host": "10.0.1.2", "port": 8766}, {"host": "127.0.0.1", "port": 8765}, {"host": "x"}]
        st.seed_nodes()
        got = json.loads((self.home / "nodes_added.json").read_text())
        self.assertEqual([(x["host"], x["port"]) for x in got], [("10.0.1.1", 8765), ("10.0.1.2", 8766)])   # no duplicates, no local ones or garbage

    def test_a_standby_that_leaves_is_disabled(self):
        c = dict(ha.DEFAULTS, **ha.new_identity("B", 2, "http://10.0.0.2:8080"))
        ha.save_conf(c)
        st = ha.Standby(SECRET)
        with mock.patch.object(ha, "restart_as") as r:
            self.assertEqual(st.leave()[0], 200)
            time.sleep(1.5)
        self.assertFalse(ha.conf()["enabled"])
        r.assert_called_once_with("off")
        st.tick()                                                                # the watchdog no longer rewrites the old configuration
        self.assertFalse(ha.conf()["enabled"])
        self.assertNotEqual(config.load()["secret"], SECRET)                     # it no longer shares the group's secret
        self.assertEqual(json.loads((self.home / "cluster.json").read_text())["secret"], config.load()["secret"])


if __name__ == "__main__":
    unittest.main()

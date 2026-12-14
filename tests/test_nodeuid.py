# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""0.48.32: a node is recognised by its own identifier, not by its IP: when its address changes (cable <-> Wi-Fi) it is not duplicated."""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import config, orch_base  # noqa: E402
from dllm.orch_base import Registry  # noqa: E402

UID = "a" * 32


def info_for(host_uid, started=None):
    return lambda secret, node, method, path, **kw: ({"uid": host_uid, "name": "n"} | ({"started": started} if started is not None else {}))


class NodeUid(unittest.TestCase):
    def reg(self):
        r = Registry("test-secret-123456789012345678901")
        n = r.add("192.168.1.198", 8765)
        n.uid, n.last_seen = UID, time.time()
        return r, n

    def follow_now(self, r, addr, uid=UID, answer_uid=UID, started=None):
        with mock.patch.object(orch_base, "call_agent", info_for(answer_uid, started)):
            n = r.handle_beacon(addr, {"http_port": 8765, "uid": uid})
            for _ in range(100):               # the follow-up runs in a thread
                if not r.moving:
                    break
                time.sleep(0.02)
        return n

    def test_same_identity_on_another_ip_does_not_duplicate_and_moves_to_the_new_one(self):
        r, n = self.reg()
        got = self.follow_now(r, "192.168.1.155")
        self.assertIs(got, n)
        self.assertEqual(len(r.all()), 1)
        self.assertEqual((n.host, n.id), ("192.168.1.155", "192.168.1.198:8765"))   # the id does not change: settings and reservations stay valid

    def test_if_another_machine_answers_nothing_changes(self):
        r, n = self.reg()
        self.follow_now(r, "192.168.1.155", answer_uid="b" * 32)
        self.assertEqual(n.host, "192.168.1.198")

    def test_no_live_switch_while_serving_a_model(self):
        r, n = self.reg()
        r.busy = lambda x: True
        self.follow_now(r, "192.168.1.155")
        self.assertEqual(n.host, "192.168.1.198")
        n.last_seen = time.time() - 60               # its previous address no longer responds: now it does move
        self.follow_now(r, "192.168.1.155")
        self.assertEqual(n.host, "192.168.1.155")

    def test_the_same_address_does_nothing(self):
        r, n = self.reg()
        self.follow_now(r, "192.168.1.198")
        self.assertEqual((n.host, len(r.all())), ("192.168.1.198", 1))

    def test_old_agent_without_uid_as_always(self):
        r = Registry("test-secret-123456789012345678901")
        a = r.handle_beacon("10.0.0.5", {"http_port": 8765})
        b = r.handle_beacon("10.0.0.6", {"http_port": 8765})
        self.assertEqual(len(r.all()), 2)
        self.assertNotEqual(a.id, b.id)

    def test_adding_by_the_new_ip_returns_the_same_node(self):
        r, n = self.reg()
        self.follow_now(r, "192.168.1.155")
        self.assertIs(r.add("192.168.1.155", 8765), n)
        self.assertEqual(len(r.all()), 1)

    def test_first_announcement_learns_the_uid(self):
        r = Registry("test-secret-123456789012345678901")
        n = r.handle_beacon("10.0.0.5", {"http_port": 8765, "uid": UID})
        self.assertEqual(n.uid, UID)
        self.assertIs(r.by_uid(UID), n)

    def test_an_already_registered_address_never_moves(self):
        """0.48.40: three agents with the same uid (shared folder or cloned machines) used to keep swapping the address endlessly."""
        r = Registry("test-secret-123456789012345678901")
        a = r.handle_beacon("10.0.0.1", {"http_port": 8765, "uid": UID})
        b = r.handle_beacon("10.0.0.1", {"http_port": 9000, "uid": UID})   # same machine, other port, same uid: still a new node
        self.assertEqual(len(r.all()), 2 if b is not a else 1)
        for _ in range(5):
            r.handle_beacon("10.0.0.1", {"http_port": 8765, "uid": UID})
        self.assertEqual({(n.host, n.http_port) for n in r.all()} >= {("10.0.0.1", 8765)}, True)

    def test_two_different_processes_with_the_same_uid_are_two_nodes(self):
        r, n = self.reg()
        n.info = {"started": 1000}
        self.follow_now(r, "192.168.1.155", started=2000)          # both addresses respond and they started at different times: a clone
        self.assertEqual(n.host, "192.168.1.198")
        self.assertEqual(sorted(x.host for x in r.all()), ["192.168.1.155", "192.168.1.198"])

    def test_the_same_process_on_two_cards_stays_where_it_was(self):
        """0.49.x: a machine with copper and fibre (DSH) answers on both at once: it must not hop from one to the other every minute."""
        r, n = self.reg()
        n.info = {"started": 1000}
        self.follow_now(r, "192.168.1.155", started=1000)
        self.assertEqual((n.host, len(r.all())), ("192.168.1.198", 1))

    def test_the_same_process_moves_to_the_other_address_when_the_first_goes_down(self):
        r, n = self.reg()
        n.info = {"started": 1000}
        n.last_seen = time.time() - 60                              # the previous address no longer responds
        self.follow_now(r, "192.168.1.155", started=1000)
        self.assertEqual((n.host, len(r.all())), ("192.168.1.155", 1))

    def test_does_not_move_again_within_a_minute(self):
        r, n = self.reg()
        self.follow_now(r, "192.168.1.155")
        self.assertEqual(n.host, "192.168.1.155")
        self.follow_now(r, "192.168.1.198")                        # beacon from the previous address: it does not go back immediately
        self.assertEqual(n.host, "192.168.1.155")

    def test_agents_on_the_same_machine_with_another_port_do_not_share_uid(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(config, "home", return_value=__import__("pathlib").Path(d)):
            self.assertNotEqual(config.node_uid(8765), config.node_uid(9001))
            self.assertEqual(config.node_uid(9001), config.node_uid(9001))
            self.assertEqual(config.node_uid(), config.node_uid(8765))


class AgentUid(unittest.TestCase):
    def test_uid_is_stable_and_has_permissions(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(config, "home", return_value=__import__("pathlib").Path(d)):
            a = config.node_uid()
            self.assertRegex(a, r"^[0-9a-f]{32}$")
            self.assertEqual(config.node_uid(), a)
            if os.name != "nt":
                self.assertEqual(oct(os.stat(os.path.join(d, "node_uid")).st_mode & 0o777), "0o600")

class TwoCards(unittest.TestCase):
    """A machine with two network cards (DSH: copper and fibre) must not be counted twice."""

    def reg(self):
        r = Registry("s")
        a, b = r.add("10.0.0.1", 8765), r.add("10.0.0.2", 8765, static=True)
        for n in (a, b):
            n.uid, n.last_seen, n.info = "uid-x", time.time(), {"started": 111, "name": "DSH"}
        return r, a, b

    def test_the_same_process_on_two_addresses_is_counted_once(self):
        r, a, b = self.reg()
        forgotten = []
        r.on_duplicate = forgotten.append
        r.dedupe()
        self.assertEqual([n.id for n in r.all()], [a.id])
        self.assertEqual([n.id for n in forgotten], [b.id])                         # and it is reported so that it is not added again at startup

    def test_two_processes_with_the_same_cloned_uid_remain_two(self):
        r, a, b = self.reg()
        b.info = {"started": 222, "name": "DSH"}
        r.dedupe()
        self.assertEqual(len(r.all()), 2)

    def test_a_down_entry_is_left_alone(self):
        r, a, b = self.reg()
        b.last_seen = time.time() - 120
        r.dedupe()
        self.assertEqual(len(r.all()), 2)



if __name__ == "__main__":
    unittest.main()


class Handover(unittest.TestCase):
    """0.48.41: the orchestrator that is about to stop hands its nodes over to another one (which has restored its backup: same secret)."""

    def agent(self, allow=("10.0.0.1", "127.0.0.1")):
        import threading
        import types
        from dllm import agent as A
        a = types.SimpleNamespace(lock=threading.RLock(), allow=set(allow), announce=["10.0.0.1:50999"], beacon_port=50999,
                                  config_file="x", a=types.SimpleNamespace(restrict_pair=True))
        a.handover = types.MethodType(A.Agent.handover, a)
        a.sync_firewall = lambda: None
        return a

    def test_the_node_starts_accepting_and_announcing_to_the_new_orchestrator(self):
        saved = {}
        a = self.agent()
        with mock.patch.object(config, "load", return_value={}), mock.patch.object(config, "save", side_effect=saved.update):
            r = a.handover({"orch_ip": "10.0.0.9", "beacon_port": 51000})
        self.assertEqual(sorted(a.allow), ["10.0.0.9", "127.0.0.1"])
        self.assertEqual((a.announce, a.beacon_port), (["10.0.0.9:51000"], 51000))
        self.assertEqual(r["allow"], ["10.0.0.9", "127.0.0.1"])
        self.assertEqual(saved["agent"]["allow_ip"], ["10.0.0.9", "127.0.0.1"])          # and it is saved for the next restart
        self.assertEqual(saved["agent"]["announce_to"], ["10.0.0.9:51000"])

    def test_with_keep_old_it_keeps_accepting_the_previous_one(self):
        a = self.agent()
        with mock.patch.object(config, "load", return_value={}), mock.patch.object(config, "save"):
            a.handover({"orch_ip": "10.0.0.9", "keep_old": True})
        self.assertEqual(sorted(a.allow), ["10.0.0.1", "10.0.0.9", "127.0.0.1"])

    def test_invalid_ip_is_rejected_without_changing_anything(self):
        a = self.agent()
        for bad in ("", "10.0.0.9; rm -rf /", "a b"):
            with self.assertRaises(ValueError):
                a.handover({"orch_ip": bad})
        self.assertEqual(sorted(a.allow), ["10.0.0.1", "127.0.0.1"])

    def test_the_orchestrator_notifies_remote_nodes_and_not_those_on_its_own_machine(self):
        import types
        from dllm import cl_opts
        reg = Registry("test-secret-123456789012345678901")
        loc, rem, off = reg.add("127.0.0.1", 8765), reg.add("10.0.0.5", 8765), reg.add("10.0.0.6", 8765)
        for n in (loc, rem):
            n.last_seen = time.time()
        calls = []
        cl = types.SimpleNamespace(reg=reg, cfg=types.SimpleNamespace(beacon_port=50999), event=lambda *a, **k: None)
        with mock.patch.object(cl_opts, "call_agent", lambda secret, n, m, p, body=None, timeout=0: calls.append((n.host, p, body))):
            r = cl_opts.OptsMixin.handover_nodes(cl, "10.0.0.9")
        self.assertEqual(calls, [("10.0.0.5", "/handover", {"orch_ip": "10.0.0.9", "keep_old": False, "beacon_port": 50999})])
        self.assertEqual({x["node"]: x["ok"] for x in r["results"]}, {"10.0.0.5:8765": True, "10.0.0.6:8765": False})

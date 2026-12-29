# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 dasehe and DLLM contributors
"""One model always ready on a computer and a bigger one that waits for another: it loads when that computer is on,
waits (not "failed") when it is off, the small one answers meanwhile, and both come back after a restart."""
import os
import signal
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("DLLM_INSECURE_NO_LOGIN", "1")
os.environ.setdefault("DLLM_NO_FIREWALL", "1")
import _proc  # noqa: E402
import test_restore  # noqa: E402
from ports import free_port  # noqa: E402


class Pair(test_restore.Cluster):
    @classmethod
    def big_computer(cls):
        return cls._spawn("big", dict(cls.base, DLLM_HOME=os.path.join(cls.tmp, "g")),
                          ["agent", "--secret", test_restore.SECRET, "--name", "big1", "--port", str(cls.gp), "--rpc-port",
                           str(cls.gr), "--bin-dir", cls.mock, "--backend", "cpu", "--mem-gb", "8", "--bw-gbps", "300",
                           "--announce-to", f"127.0.0.1:{cls.bp}", "--beacon-interval", "0.5"])

    def slots(self):
        return {x["slot"]: x for x in self.api("GET", "/api/state")[1]["slots"]}

    def switch_off(self, p):
        _proc.killpg(p.pid, signal.SIGTERM)
        p.wait(timeout=20)

    def test_small_stays_and_big_follows_its_computer(self):
        cls = type(self)
        cls.gp, cls.gr = free_port(), free_port()
        big = lambda: self.slots().get(1) or {}
        address = f"127.0.0.1:{cls.gp}"           # the big computer has never answered: only its address is known
        for model, slot, node, device in (("small.gguf", 0, "n1", "cpu"), ("other.gguf", "new", address, "auto")):
            code, body = self.api("POST", "/api/load", {"model": model, "ctx": 512, "slot": slot, "targets": [{"node": node, "device": device}]})
            self.assertEqual(code, 202, body)
        self.wait(lambda: self.slots()[0]["state"] == "READY" and big().get("state") == "ERROR", 60, "small ready, big waiting")
        self.assertEqual(big()["waiting"], [address])
        code, body = self.api("POST", "/v1/chat/completions", {"model": "other.gguf", "max_tokens": 4, "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(code, 200, body)          # answered by the small one
        agent = self.big_computer()
        self.wait(lambda: big().get("state") == "READY", 60, "big loads when its computer is on")
        self.assertEqual(big()["waiting"], [])
        self.assertEqual([t["node"] for t in big()["targets"]], ["big1"])      # shown by its name once it has answered
        # paused by its owner while still on: the model leaves it at once and comes back when resumed
        nid = next(n["id"] for n in self.api("GET", "/api/state")[1]["nodes"] if n["name"] == "big1")
        self.assertEqual(self.api("POST", "/api/node/settings", {"node": nid, "enabled": False})[0], 200)
        self.wait(lambda: big().get("waiting") == ["big1"], 60, "leaves the paused computer")
        self.assertEqual(self.slots()[0]["state"], "READY")
        self.assertEqual(self.api("POST", "/api/node/settings", {"node": nid, "enabled": True})[0], 200)
        self.wait(lambda: big().get("state") == "READY", 60, "back when resumed")
        self.switch_off(agent)
        self.wait(lambda: big().get("waiting") == ["big1"], 90, "big waits again")
        self.assertEqual(self.slots()[0]["state"], "READY")
        import json
        saved = lambda: [(e["slot"], e["model"]) for e in json.load(open(os.path.join(cls.tmp, "o", "loaded.json")))["slots"]]
        self.assertEqual(self.api("POST", "/api/slot/pin", {"slot": 0, "pinned": False})[0], 200)
        self.assertEqual(saved(), [(1, "other.gguf")])                  # unpinned: not brought back
        self.assertEqual(self.api("POST", "/api/slot/pin", {"slot": 0, "pinned": True})[0], 200)
        self.assertEqual(saved(), [(0, "small.gguf"), (1, "other.gguf")])
        self.assertEqual(self.api("POST", "/api/slot/pin", {"slot": 5, "pinned": True})[0], 400)
        self.stop_orch()
        self.start_orch()
        self.wait(lambda: self.slots()[0]["state"] == "READY", 60, "the small one does not wait for the absent computer")
        self.big_computer()
        self.wait(lambda: big().get("state") == "READY", 200, "big comes back")
        # unloading removes the slot
        self.assertEqual(self.api("POST", "/api/unload", {"slot": 1})[0], 200)
        self.wait(lambda: 1 not in self.slots(), 60, "slot removed")
        # the automatic load into a new slot with chosen computers: loads, checks and reports
        code, body = self.api("POST", "/api/load", {"model": "other.gguf", "ctx": 512, "slot": "new", "auto": True,
                                                   "targets": [{"node": "big1", "device": "auto"}]})
        self.assertEqual((code, body["slot"]), (202, 1), body)
        job = lambda: self.api("GET", "/api/state")[1]["jobs"]["auto"]
        self.wait(lambda: job()["state"] in ("done", "error"), 60, "automatic load")
        self.assertEqual(job()["state"], "done", job())


class Join(test_restore.Cluster):
    """Two chosen computers, only the slower one on: the model loads there and moves when the faster one appears."""

    def test_split_again_when_the_other_computer_appears(self):
        cls = type(self)

        def agent(name, bw, port, rpc):
            return cls._spawn(name, dict(cls.base, DLLM_HOME=os.path.join(cls.tmp, name)),
                              ["agent", "--secret", test_restore.SECRET, "--name", name, "--port", str(port), "--rpc-port", str(rpc),
                               "--bin-dir", cls.mock, "--backend", "cpu", "--mem-gb", "8", "--bw-gbps", bw,
                               "--announce-to", f"127.0.0.1:{cls.bp}", "--beacon-interval", "0.5"])
        slot = lambda: {x["slot"]: x for x in self.api("GET", "/api/state")[1]["slots"]}[0]
        on = lambda: sorted({a["name"] for a in slot()["assignments"]})
        agent("slow", "5", free_port(), free_port())
        self.wait(lambda: any(n["name"] == "slow" and n["up"] for n in self.api("GET", "/api/state")[1]["nodes"]), 40, "node")
        code, body = self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 512, "slot": 0,
                                                   "targets": [{"node": "slow", "device": "auto"}, {"node": "fast", "device": "auto"}]})
        self.assertEqual(code, 202, body)
        self.wait(lambda: slot()["state"] == "READY", 60, "loads with the computer that is on")
        self.assertEqual((on(), slot()["absent"]), (["slow"], ["fast"]))
        agent("fast", "400", free_port(), free_port())
        self.wait(lambda: slot()["state"] == "READY" and "fast" in on(), 120, "split again with the computer that appeared")
        self.assertEqual(slot()["absent"], [])


if __name__ == "__main__":
    unittest.main()

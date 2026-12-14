# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Admission queue with priorities and session affinity (0.41.0): real agent and orchestrator, mock binaries."""
import http.client
import json
import os
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_restore import Cluster, slow  # noqa: E402


@slow
@unittest.skipIf(os.name == "nt", "uses POSIX process groups and mocks with a shebang")
class Concurrency(Cluster):
    @classmethod
    def setUpClass(cls):
        os.environ["DLLM_QUEUE_WAIT"] = "6"      # the queue rejects (429) after 6 s: tested below
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        os.environ.pop("DLLM_QUEUE_WAIT", None)

    def settings(self, parallel):
        self.api("POST", "/api/models/settings", {"model": "small.gguf", "settings": {"parallel": parallel}})

    def load_small(self, parallel):
        for k in sorted(self.slots(), reverse=True):
            if self.slots()[k]["model"]:
                self.api("POST", "/api/unload", {"slot": k})
        self.wait(lambda: not any(s["model"] for s in self.slots().values()), 30, "unloaded")
        self.settings(parallel)
        self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048})
        self.wait(self.ready(1), 60, "small ready")

    def ask(self, out, key, body=None, headers=None, stream=False):
        body = dict({"model": "x", "messages": [{"role": "user", "content": key}]}, **(body or {}))
        if stream:
            body["stream"] = True

        def run():
            c = http.client.HTTPConnection("127.0.0.1", self.op, timeout=120)
            c.request("POST", "/v1/chat/completions", body=json.dumps(body),
                      headers=dict({"Content-Type": "application/json", "X-DLLM-Lang": "en"}, **(headers or {})))
            r = c.getresponse()
            data = r.read().decode()
            out.append((key, r.status, data, time.time()))
            c.close()
        th = threading.Thread(target=run)
        th.start()
        return th

    def test_1_priority_jumps_the_queue(self):
        self.load_small(1)
        out = []
        ths = [self.ask(out, "A", {"_sleep": 2}, {"X-DLLM-Priority": "5"})]
        time.sleep(0.5)
        for key, prio in (("B", 8), ("C", 8), ("D", 1)):    # B, C and D arrive while A occupies the only lane
            ths.append(self.ask(out, key, {"_sleep": 0.5}, {"X-DLLM-Priority": str(prio)}))
            time.sleep(0.2)
        q = self.slots()[0]["queue"]
        self.assertEqual((q["capacity"], q["active"], q["queued"]), (1, 1, 3), q)
        for th in ths:
            th.join(60)
        self.assertEqual([k for k, st, _, _ in sorted(out, key=lambda x: x[3])], ["A", "D", "B", "C"])
        self.assertTrue(all(st == 200 for _, st, _, _ in out))
        q = self.slots()[0]["queue"]
        self.assertEqual((q["active"], q["queued"], q["served"]), (0, 0, 4))
        self.assertGreater(q["wait_p95_ms"], 1000)
        prom = http.client.HTTPConnection("127.0.0.1", self.op, timeout=10)
        prom.request("GET", "/metrics")
        txt = prom.getresponse().read().decode()
        self.assertIn("dllm_slot_queued_requests", txt)
        self.assertIn("dllm_slot_queue_wait_p95_ms", txt)

    def test_2_session_affinity(self):
        self.load_small(3)                                     # explicit `parallel`: DLLM knows the lanes
        def lane(key, sleep=0):
            out = []
            self.ask(out, key, {"_sleep": sleep}).join(30)
            return json.loads(out[0][2])["mock"]["received"]["id_slot"]
        a1 = lane("conversation A")
        self.assertIn(a1, (0, 1, 2))
        self.assertEqual(lane("conversation A"), a1)           # same conversation -> same lane
        self.assertEqual(lane("conversation A"), a1)
        out = []                                               # another conversation, with A occupying its lane
        th = self.ask(out, "conversation A", {"_sleep": 1.5})
        time.sleep(0.4)
        b = lane("conversation B")
        th.join(30)
        self.assertNotEqual(b, a1)
        self.assertEqual(lane("conversation B"), b)
        self.assertEqual(lane("conversation A"), a1)

    def test_3_without_parallel_no_lane_is_pinned(self):
        for k in sorted(self.slots(), reverse=True):
            self.api("POST", "/api/unload", {"slot": k})
        self.wait(lambda: not any(s["model"] for s in self.slots().values()), 30, "unloaded")
        self.api("POST", "/api/models/settings", {"model": "small.gguf", "settings": {"parallel": None}})
        self.api("POST", "/api/load", {"model": "small.gguf", "ctx": 2048})
        self.wait(self.ready(1), 60, "small ready")
        out = []
        self.ask(out, "hello").join(30)
        self.assertNotIn("id_slot", json.loads(out[0][2])["mock"]["received"])   # llama.cpp chooses by similarity
        self.assertEqual(self.slots()[0]["queue"]["capacity"], 4)               # assumed lanes = llama.cpp's auto

    def test_4_streaming_notice_while_waiting(self):
        self.load_small(1)
        out = []
        a = self.ask(out, "busy", {"_sleep": 3})
        time.sleep(0.4)
        b = self.ask(out, "waits", stream=True, headers={"X-DLLM-Priority": "3"})
        a.join(30)
        b.join(30)
        data = {k: (st, d) for k, st, d, _ in out}
        self.assertEqual(data["waits"][0], 200)
        self.assertIn("In queue", data["waits"][1])          # queue notice (requested language: English)
        self.assertIn("tok0", data["waits"][1])
        self.assertLess(data["waits"][1].index("dllm-wait"), data["waits"][1].index("tok0"))

    def test_5_too_long_in_the_queue_gives_429(self):
        self.load_small(1)
        out = []
        a = self.ask(out, "busy", {"_sleep": 9})              # longer than DLLM_QUEUE_WAIT (6 s)
        time.sleep(0.4)
        b = self.ask(out, "gives up")
        b.join(30)
        got = {k: (st, d) for k, st, d, _ in out}
        self.assertEqual(got["gives up"][0], 429, got)
        self.assertIn("saturated", got["gives up"][1])   # requested language: English
        a.join(60)

    def test_6_user_priority(self):
        st, v = self.api("GET", "/api/users")
        self.assertEqual(v["users"]["admin"]["priority"], 5)
        self.assertEqual(self.api("POST", "/api/users/priority", {"name": "admin", "priority": 2})[0], 200)
        self.assertEqual(self.api("GET", "/api/users")[1]["users"]["admin"]["priority"], 2)
        for bad in (0, 10, "x", True, None):
            self.assertEqual(self.api("POST", "/api/users/priority", {"name": "admin", "priority": bad})[0], 400, bad)
        self.assertEqual(self.api("POST", "/api/users/priority", {"name": "nobody", "priority": 3})[0], 400)
        self.api("POST", "/api/users/priority", {"name": "admin", "priority": 5})


if __name__ == "__main__":
    unittest.main()

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""0.49.x: unsynchronized clocks. The signer stamps the receiver's time, learned from the authenticated 401 response; the receiver does not change."""
import hashlib
import hmac
import http.server
import json
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import auth, clock, ha, orch_base  # noqa: E402
from dllm.orch_base import AgentError, Node  # noqa: E402

SECRET = "test-secret-123456789012345"


def stamp(secret, ts, sig):
    return f"{ts}|" + hmac.new(secret.encode(), f"time|{ts}|{sig}".encode(), hashlib.sha256).hexdigest()


class Learning(unittest.TestCase):
    def setUp(self):
        clock.forget()
        self.addCleanup(clock.forget)

    def test_the_authenticated_receiver_time_is_learned_discounting_the_trip(self):
        now = clock.wall()
        h = stamp(SECRET, int(now + 3000), "signature-1")
        self.assertTrue(clock.learn(SECRET, "10.0.0.1:8765", h, "signature-1", now - 0.2, now + 0.2))
        self.assertAlmostEqual(clock.offset("10.0.0.1:8765"), 3000, delta=1.5)
        self.assertAlmostEqual(clock.now_for("10.0.0.1:8765"), clock.wall() + 3000, delta=1.5)
        self.assertEqual(clock.offset("10.0.0.2:8765"), 0.0)                                      # another machine: no change

    def test_it_does_not_trust_a_time_without_a_valid_mac_or_from_another_request(self):
        now = clock.wall()
        for h in (f"{int(now + 3000)}|{'0' * 64}", stamp("other-secret", int(now + 3000), "f"), stamp(SECRET, int(now + 3000), "other-signature"), "garbage", "", None):
            self.assertFalse(clock.learn(SECRET, "10.0.0.1:8765", h, "f", now, now), h)
        self.assertEqual(clock.offset("10.0.0.1:8765"), 0.0)

    def test_an_absurd_offset_or_one_equal_to_the_learned_one_does_not_count(self):
        now = clock.wall()
        self.assertFalse(clock.learn(SECRET, "k", stamp(SECRET, int(now + 10 * 365 * 86400), "f"), "f", now, now))      # more than a year: it is an error
        self.assertTrue(clock.learn(SECRET, "k", stamp(SECRET, int(now + 500), "f"), "f", now, now))
        self.assertFalse(clock.learn(SECRET, "k", stamp(SECRET, int(now + 501), "f"), "f", now, now))                   # almost equal: not retried
        self.assertTrue(clock.learn(SECRET, "k", stamp(SECRET, int(now + 560), "f"), "f", now, now))                    # that machine's clock moved

    def test_signing_stamps_the_receiver_time_and_the_receiver_does_not_change(self):
        now = clock.wall()
        clock.learn(SECRET, "10.0.0.1:8765", stamp(SECRET, int(now + 3000), "f"), "f", now, now)
        h = orch_base._headers(SECRET, "GET", "/info", b"", "10.0.0.1:8765")
        self.assertAlmostEqual(int(h["X-DLLM-Time"]), now + 3000, delta=2)
        # a receiver whose clock is 3000 s ahead accepts that message, and one with the real time rejects it (it is not an open door)
        bh = auth.body_hash(b"")
        with mock.patch.object(clock, "SKEW", 3000.0):
            self.assertTrue(auth.verify_request(SECRET, "GET", "/info", bh, h["X-DLLM-Time"], h["X-DLLM-Sig"]))
        self.assertFalse(auth.verify_request(SECRET, "GET", "/info", bh, h["X-DLLM-Time"], h["X-DLLM-Sig"]))
        # a replay after 60 s on the receiver's clock is not valid either
        with mock.patch.object(clock, "SKEW", 3000.0 + 61):
            self.assertFalse(auth.verify_request(SECRET, "GET", "/info", bh, h["X-DLLM-Time"], h["X-DLLM-Sig"]))

    def test_announcements_with_a_valid_signature_are_valid_even_if_the_clock_does_not_match(self):
        data = auth.sign_beacon(SECRET, {"name": "n", "http_port": 8765, "ts": time.time() - 5 * 3600})
        self.assertEqual(auth.verify_beacon(SECRET, data)["name"], "n")
        self.assertIsNone(auth.verify_beacon("other", data))
        self.assertIsNone(auth.verify_beacon(SECRET, data.replace(b"n", b"m")))
        self.assertIsNone(auth.verify_beacon(SECRET, data, skew=120))                           # with an explicit window it can still be required


class Server(unittest.TestCase):
    """call_agent and peer_request against a server whose clock is 3000 s ahead: the first request is retried on its own and the following ones are not."""

    def setUp(self):
        clock.forget()
        self.addCleanup(clock.forget)
        outer = self
        self.hits = []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(s, *a):
                pass

            def do_GET(s):
                server_now = time.time() + outer.server_skew
                ok = abs(server_now - int(s.headers["X-DLLM-Time"])) <= 60 and \
                    hmac.compare_digest(auth.sign_request(SECRET, "GET", s.path, s.headers["X-DLLM-Body"], int(s.headers["X-DLLM-Time"]))[1], s.headers["X-DLLM-Sig"])
                outer.hits.append(ok)
                body = json.dumps({"ok": True} if ok else {"error": "invalid signature"}).encode()
                s.send_response(200 if ok else 401)
                if not ok:
                    s.send_header("X-DLLM-Time", stamp(SECRET, int(server_now), s.headers["X-DLLM-Sig"]))
                s.send_header("Content-Length", str(len(body)))
                s.end_headers()
                s.wfile.write(body)
        self.server_skew = 3000.0
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        self.port = self.srv.server_address[1]

    def test_call_agent_learns_and_retries_only_once(self):
        node = Node("127.0.0.1", self.port)
        self.assertEqual(orch_base.call_agent(SECRET, node, "GET", "/info", timeout=3), {"ok": True})
        self.assertEqual(self.hits, [False, True])                                              # a 401 and the retry with the server time
        self.hits.clear()
        orch_base.call_agent(SECRET, node, "GET", "/info", timeout=3)
        self.assertEqual(self.hits, [True])                                                     # already learned: no overhead
        self.server_skew = -2000.0                                                              # the server clock moves a lot: it is learned again
        self.hits.clear()
        self.assertEqual(orch_base.call_agent(SECRET, node, "GET", "/info", timeout=3), {"ok": True})
        self.assertEqual(self.hits, [False, True])

    def test_wrong_secret_is_not_retried_and_nothing_is_learned(self):
        node = Node("127.0.0.1", self.port)
        with self.assertRaises(AgentError) as e:
            orch_base.call_agent("another-different-secret-123456789012", node, "GET", "/info", timeout=3)
        self.assertEqual(e.exception.status, 401)
        self.assertEqual(self.hits, [False])                                                    # a single request
        self.assertEqual(clock.offset(clock.key("127.0.0.1", self.port)), 0.0)

    def test_peer_request_between_orchestrators_too(self):
        self.assertEqual(ha.peer_request(SECRET, f"http://127.0.0.1:{self.port}", "GET", "/api/ha/peer/status"), {"ok": True})
        self.assertEqual(self.hits, [False, True])
        with self.assertRaises(AgentError) as e:
            ha.peer_request("another-different-secret-123456789012", f"http://127.0.0.1:{self.port}", "GET", "/x")
        self.assertEqual(e.exception.status, 401)
        self.assertIn("secret", str(e.exception))


class Forwarding(unittest.TestCase):
    def test_the_signed_real_ip_is_valid_with_different_clocks(self):
        from dllm import ha_proxy
        with mock.patch.object(clock, "SKEW", 0.0):
            v = ha_proxy.sign_forward(SECRET, "203.0.113.9", clock.wall() + 3000)         # the standby stamps the active one's time (3000 s ahead)
        with mock.patch.object(clock, "SKEW", 3000.0):
            self.assertEqual(ha_proxy.verify_forward(SECRET, v, "10.0.0.2", {"10.0.0.2"}), "203.0.113.9")
        self.assertIsNone(ha_proxy.verify_forward(SECRET, v, "10.0.0.2", {"10.0.0.2"}))     # with the standby's real time it no longer matches


if __name__ == "__main__":
    unittest.main()


class Strict(unittest.TestCase):
    def tearDown(self):
        clock.set_strict(False)
        clock.forget()

    def test_strict_neither_compensates_nor_learns(self):
        k = "h:1"
        clock._offsets[k] = 500.0
        self.assertAlmostEqual(clock.now_for(k), clock.wall() + 500.0, delta=1)
        clock.set_strict(True)
        self.assertAlmostEqual(clock.now_for(k), clock.wall(), delta=1)
        hdr = clock.server_stamp("s", "sig")
        t = int(hdr.split("|")[0]) + 900
        self.assertFalse(clock.learn("s", k, f"{t}|" + hdr.split("|")[1], "sig", 0, 0))
        self.assertEqual(clock.offset(k), 0.0)

    def test_strict_requires_a_window_in_beacons(self):
        import json, hmac, hashlib
        p = json.dumps({"ts": time.time() - 900})
        env = json.dumps({"p": p, "sig": hmac.new(b"s", p.encode(), hashlib.sha256).hexdigest()}).encode()
        self.assertIsNotNone(auth.verify_beacon("s", env))
        clock.set_strict(True)
        self.assertIsNone(auth.verify_beacon("s", env))

# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 dasehe and DLLM contributors
"""A computer somebody is using: what counts as in use, what DLLM may take from it and when a model has to move."""
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from dllm import cl_yield, telemetry

G = 1 << 30


def node(os_name="Windows 11", other=0, total=16 * G, name="pc"):
    return NS(id=name, name=name, info={"os": os_name, "gpu_other": other, "gpu": {"total": total}})


class Fake(cl_yield.YieldMixin):
    def __init__(self, n, mode=None):
        self.n, self.mode, self.parent, self.used = n, mode, None, [n.id]
        self.reg = NS(all=lambda: [n], is_up=lambda x: True, get=lambda i: n)
        self.ledger = NS(res={0: {"vram": {n.id: 10 * G}}})

    def node_settings(self, name):
        return {"when_used": self.mode} if self.mode else {}

    def event(self, *a, **k):
        pass

    def later(self, seconds):
        self.now = getattr(self, "now", 1000.0) + seconds
        with mock.patch.object(cl_yield.time, "time", return_value=self.now):
            self.track_use()


class Yield(unittest.TestCase):
    def test_in_use_only_after_a_while_and_free_again_after_a_longer_one(self):
        f = Fake(node(other=7 * G))
        f.later(0)
        f.later(10)
        self.assertFalse(f.in_use(f.n))
        f.later(11)
        self.assertEqual(f.yielded(), {"pc"})
        f.n.info["gpu_other"] = G // 3
        f.later(5)
        f.later(60)
        self.assertTrue(f.in_use(f.n))
        f.later(31)
        self.assertFalse(f.in_use(f.n))

    def test_default_by_system_and_what_each_mode_does(self):
        self.assertEqual((Fake(node()).when_used(node()), Fake(node()).when_used(node("Linux 6.8"))), ("yield", "share"))
        for mode, squeezed, cap in (("yield", "pc", 8 * G), ("share", "pc", 8 * G), ("ignore", None, 14 * G)):
            f = Fake(node(other=7 * G), mode)
            f.later(0)
            f.later(25)
            self.assertEqual((f.squeezed(), f.cap_for_others(f.n, 14 * G)), (squeezed, cap), mode)

    def test_a_paused_computer_is_left_at_once(self):
        """Disabled in the panel: whatever runs on it moves, without waiting and whatever it is being used for."""
        f = Fake(node("Linux"))
        f.node_settings = lambda name: {"enabled": False}
        self.assertEqual((f.squeezed(), f.yielded(), f.limited_by_use()), ("pc", {"pc"}, {"pc"}))

    def test_share_stays_while_the_model_still_fits(self):
        f = Fake(node("Linux", other=3 * G))
        f.later(0)
        f.later(25)
        self.assertIsNone(f.squeezed())

    def test_own_memory_from_nvidia_smi(self):
        out = "100, 8000\n200, 500\n"
        self.assertEqual(telemetry.parse_compute_apps(out, {100}), 8000 << 20)
        self.assertIsNone(telemetry.parse_compute_apps("100, [N/A]\n", {100}))


if __name__ == "__main__":
    unittest.main()

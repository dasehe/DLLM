# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Automatic load (simple mode): calibrate only the first time and alone, remember the fastest, check the answer."""
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from dllm import cl_auto
from dllm.orch_base import ERROR, LOADING, READY


class Fake(cl_auto.AutoLoadMixin):
    def __init__(self, d, candidates=("auto", "a GPU"), fail_with_targets=False, settings=None):
        self.d, self.candidates, self.fail, self.st = d, list(candidates), fail_with_targets, settings or {}
        self.slots = {0: NS(desired=None, state="IDLE", error="", resolve_model=lambda m: m)}
        self.manual = []
        self.jobs, self.loads, self.calibrations, self.cfg = {}, [], 0, NS(load_timeout=5)
        self.models = NS(settings=lambda m: self.st)
        self.reg = NS(is_up=lambda n: True)

    def _auto_file(self):
        return Path(self.d) / "auto_place.json"

    def compute_nodes(self):
        return [NS(id="n1", name="n1"), NS(id="n2", name="n2")]

    def node_settings(self, name):
        return {}

    def event(self, *a, **k):
        pass

    def calib_preview(self, model, ctx):
        return {"candidates": self.candidates}

    def start_calibration(self, model, ctx, confirm):
        self.calibrations += 1
        self.jobs["calib"] = {"state": "done", "best": 1, "results": [
            {"targets": [], "tok_s": 5}, {"targets": [{"node": "n2", "device": "gpu"}], "tok_s": 9}]}

    def load_model(self, model, ctx, slot, pinned, targets, layout=None):
        self.loads.append(targets or layout)
        self.manual.append(targets)
        slot = max(self.slots) + 1 if slot == "new" else slot
        s = self.slots.setdefault(slot, NS(desired=None, state="IDLE", error=""))
        s.desired, s.state = (model, ctx), (ERROR if (targets or layout) and self.fail else READY)
        return slot

    def _waiting_for(self, c):
        return ["off"] if c.state == ERROR else []

    def _calib_measure_one(self, s0):
        return 12.5, None


def run(f, model="m", ctx=4096, **kw):
    out = f.start_auto(model, ctx, **kw)
    end = time.time() + 5
    while f.jobs["auto"]["state"] in ("calibrating", "loading", "checking") and time.time() < end:
        time.sleep(0.01)
    return out, f.jobs["auto"]


class AutoLoad(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_first_time_calibrates_and_the_next_one_reuses_the_fastest(self):
        f = Fake(self.d)
        out, job = run(f)
        self.assertEqual((out["calibrating"], job["state"], job["tok_s"]), (True, "done", 12.5))
        self.assertEqual(f.loads, [[{"node": "n2", "device": "gpu"}]])
        f2 = Fake(self.d)
        out, job = run(f2)
        self.assertEqual((out["calibrating"], f2.calibrations, job["state"]), (False, 0, "done"))
        self.assertEqual(f2.loads, f.loads)

    def test_a_measured_placement_is_a_starting_point_not_a_manual_choice(self):
        f = Fake(self.d)
        run(f)
        run(f2 := Fake(self.d))
        self.assertEqual((f.manual, f2.manual), ([None], [None]))

    def test_new_slot_with_chosen_computers_that_are_off_stays_waiting(self):
        f = Fake(self.d, fail_with_targets=True)
        f.slots[0] = NS(desired=("small", 4096), state=READY, resolve_model=lambda m: m)
        out, job = run(f, slot="new", targets=[{"node": "off", "device": "gpu"}])
        self.assertEqual((out["slot"], job["state"], f.calibrations), (1, "done", 0))

    def test_with_another_model_loaded_it_does_not_calibrate(self):
        f = Fake(self.d)
        f.slots[1] = NS(desired=("other", 4096), state=READY)
        out, job = run(f)
        self.assertEqual((out["calibrating"], f.loads, job["state"]), (False, [None], "done"))

    def test_one_possible_placement_is_not_calibrated(self):
        f = Fake(self.d, candidates=["auto"])
        self.assertFalse(run(f)[0]["calibrating"])

    def test_a_remembered_placement_that_fails_goes_back_to_automatic(self):
        run(Fake(self.d))
        f = Fake(self.d, fail_with_targets=True)
        _, job = run(f)
        self.assertEqual((f.loads[-1], job["state"]), (None, "done"))
        self.assertEqual(f._auto_places(), {})

    def test_embedding_models_are_not_asked_to_chat(self):
        _, job = run(Fake(self.d, candidates=["auto"], settings={"embeddings": True}))
        self.assertEqual((job["state"], job["tok_s"]), ("done", None))

    def test_only_one_at_a_time(self):
        f = Fake(self.d)
        f.jobs["auto"] = {"state": "loading"}
        with self.assertRaises(cl_auto.Busy):
            f.start_auto("m", 4096)


if __name__ == "__main__":
    unittest.main()

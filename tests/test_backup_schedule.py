# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Scheduled backups: always encrypted, 600 permissions, retention (only deletes its own), validation and hidden passphrase."""
import json
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import backup, backup_schedule  # noqa: E402


class ScheduleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        self.home.mkdir()
        (self.home / "config.json").write_text('{"secret": "s"}')
        self.events = []
        self.s = backup_schedule.BackupScheduler(
            self.home, lambda pw, logs: backup.build(self.home, [], "t", "h", logs, pw),
            event=lambda m, lv: self.events.append((lv, m)), host="orch")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_validation(self):
        for bad in ({"enabled": True}, {"every_hours": 0}, {"keep": 101}, {"dir": "relative/x"},
                    {"passphrase": "short"}, {"other": 1}, [1]):
            with self.assertRaises(backup_schedule.ScheduleError, msg=bad):
                self.s.configure(bad)
        with self.assertRaises(backup_schedule.ScheduleError):
            self.s.run_now()  # no passphrase, no backup
        self.assertFalse(self.s.due())

    def test_encrypted_backups_and_retention(self):
        out = self.tmp / "nas"
        out.mkdir()
        (out / "mine.txt").write_text("do not touch")
        (out / "dllm-manual.dllmbak").write_bytes(b"x")  # the user's manual backup: it is not deleted
        v = self.s.configure({"enabled": True, "every_hours": 6, "keep": 2, "dir": str(out),
                              "passphrase": "secret-phrase-1"})
        self.assertNotIn("secret-phrase-1", json.dumps(v))
        self.assertTrue(v["has_passphrase"])
        self.assertTrue(self.s.due())                          # never done: it is due now
        names = []
        for _ in range(3):
            r = self.s.run_now()
            self.assertTrue(r["ok"], r)
            names.append(Path(r["file"]).name)
            time.sleep(1.05)                                   # names with different seconds
        left = sorted(p.name for p in out.iterdir())
        self.assertEqual(left, sorted(["mine.txt", "dllm-manual.dllmbak"] + names[1:]))
        f = out / names[-1]
        blob = f.read_bytes()
        self.assertTrue(backup.is_encrypted(blob))
        man, files = backup.open_backup(blob, "secret-phrase-1")
        self.assertIn("config.json", files)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE((self.home / "backup_schedule.json").stat().st_mode), 0o600)
        self.assertFalse(self.s.due())                         # just done
        self.assertTrue(self.s.due(now=time.time() + 6 * 3600 + 1))
        # empty keeps the passphrase; the view shows the last backup and files
        v = self.s.configure({"passphrase": "", "keep": 5})
        self.assertTrue(v["has_passphrase"] and v["last"]["ok"])
        self.assertEqual(len(v["files"]), 2)
        self.assertTrue(any(lv == "info" and "encrypted" in m for lv, m in self.events))
        # persistence
        s2 = backup_schedule.BackupScheduler(self.home, lambda *a: b"", host="orch")
        self.assertEqual((s2.view()["keep"], s2.view()["enabled"]), (5, True))

    def test_failure_is_recorded(self):
        def boom(pw, logs):
            raise OSError("disk full")
        s = backup_schedule.BackupScheduler(self.home, boom, event=lambda m, lv: self.events.append((lv, m)))
        s.configure({"passphrase": "secret-phrase-1", "dir": str(self.tmp / "x")})
        r = s.run_now()
        self.assertFalse(r["ok"])
        self.assertIn("disk full", s.view()["last"]["error"])
        self.assertEqual(self.events[-1][0], "error")


if __name__ == "__main__":
    unittest.main()

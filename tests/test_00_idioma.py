# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Tests check messages in the source language (English): DLLM_LANG=en is fixed for the whole run (this module is imported first)."""
import os
os.environ["DLLM_NO_FIREWALL"] = "1"  # tests never touch the computer's firewall
os.environ["DLLM_POWER_DRYRUN"] = "1"  # nor the power settings (suspend, network adapters…)
import unittest

os.environ["DLLM_LANG"] = "en"


class Language(unittest.TestCase):
    def test_language_of_the_tests(self):
        self.assertEqual(os.environ["DLLM_LANG"], "en")

# Tests before the users ones talk to the panel without signing in: login is disabled only for them
# (the variable only works with the orchestrator on loopback). test_users.py tests the real login.
os.environ["DLLM_INSECURE_NO_LOGIN"] = "1"

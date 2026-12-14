# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Marks the end-to-end tests (they start real agents and orchestrators with mock binaries): slow.
`DLLM_FAST=1` (or `python scripts/run_tests.py --fast`) skips them to iterate quickly; the full suite includes them."""
import os
import unittest

slow = unittest.skipIf(os.environ.get("DLLM_FAST") == "1", "slow E2E (DLLM_FAST=1)")

#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Runs the test suite, module by module and in parallel.

  python scripts/run_tests.py            full suite (all modules, in parallel)
  python scripts/run_tests.py --fast     without the end-to-end tests (seconds instead of minutes)
  python scripts/run_tests.py -j 1       one module at a time (like `unittest discover`)
  python scripts/run_tests.py test_firewall test_i18n     only those modules

Each module runs in its own process with the same environment that test_00_idioma sets (source language, no login on
loopback, firewall untouched). Prints the time of each module and fails if any fails. Standard library only."""
import argparse
import concurrent.futures
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"


def run_module(name, fast, slot):
    base = 20000 + slot * 200  # own range of internal llama-server ports: modules run at the same time
    env = dict(os.environ, DLLM_SLOT_PORTS=f"{base}-{base + 150}", DLLM_LANG="es", DLLM_NO_FIREWALL="1", DLLM_POWER_DRYRUN="1", DLLM_INSECURE_NO_LOGIN="1", PYTHONPATH=str(ROOT),
               PYTHONWARNINGS="ignore")
    if fast:
        env["DLLM_FAST"] = "1"
    t0 = time.time()
    p = subprocess.run([sys.executable, "-m", "unittest", f"tests.{name}"], cwd=ROOT, env=env, capture_output=True,
                       text=True)
    out = (p.stdout or "") + (p.stderr or "")
    m = re.search(r"Ran (\d+) tests?", out)
    sk = re.search(r"skipped=(\d+)", out)
    return {"name": name, "rc": p.returncode, "ran": int(m.group(1)) if m else 0, "skipped": int(sk.group(1)) if sk else 0,
            "secs": time.time() - t0, "out": out}


def main():
    for stream in (sys.stdout, sys.stderr):   # Windows console (cp1252) over SSH: the ✓ and ✗ did not fit
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("modules", nargs="*", help="modules to run (default: all)")
    ap.add_argument("--fast", action="store_true", help="skips the end-to-end tests (DLLM_FAST=1)")
    ap.add_argument("-j", "--jobs", type=int, default=min(4, os.cpu_count() or 1), help="modules in parallel")
    a = ap.parse_args()
    mods = [m.removesuffix(".py") if hasattr(str, "removesuffix") else re.sub(r"\.py$", "", m) for m in a.modules] or \
        sorted(p.stem for p in TESTS.glob("test_*.py"))
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, a.jobs)) as ex:
        res = list(ex.map(lambda im: run_module(im[1], a.fast, im[0]), enumerate(mods)))
    bad = [r for r in res if r["rc"] != 0]
    for r in sorted(res, key=lambda r: -r["secs"]):
        print(f"{'✗' if r['rc'] else '✓'} {r['name']:<28} {r['ran']:>4} tests {r['secs']:>6.1f} s"
              + (f" · {r['skipped']} skipped" if r["skipped"] else ""))
    print(f"\n{sum(r['ran'] for r in res)} tests in {len(res)} modules, {time.time() - t0:.0f} s"
          f"{' (fast: no E2E)' if a.fast else ''}" + (f" · FAILED {len(bad)}" if bad else " · all OK"))
    for r in bad:
        print(f"\n===== {r['name']} =====")
        print("\n".join(l for l in r["out"].splitlines() if not l.lstrip().startswith("File \"")
                        and "ResourceWarning" not in l)[-3500:])
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

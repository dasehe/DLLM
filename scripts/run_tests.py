#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Ejecuta la suite de tests, por módulos y en paralelo.

  python scripts/run_tests.py            suite completa (todos los módulos, en paralelo)
  python scripts/run_tests.py --fast     sin las pruebas de extremo a extremo (segundos en vez de minutos)
  python scripts/run_tests.py -j 1       un módulo cada vez (como `unittest discover`)
  python scripts/run_tests.py test_firewall test_i18n     solo esos módulos

Cada módulo corre en su propio proceso con el mismo entorno que fija test_00_idioma (idioma de origen, sin login en
loopback, sin tocar el cortafuegos). Muestra el tiempo de cada módulo y falla si falla alguno. Solo biblioteca estándar."""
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
    base = 20000 + slot * 200  # rango propio de puertos internos de llama-server: los módulos corren a la vez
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
    for stream in (sys.stdout, sys.stderr):   # consola de Windows (cp1252) por SSH: los ✓ y ✗ no cabían
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("modules", nargs="*", help="módulos a ejecutar (por defecto, todos)")
    ap.add_argument("--fast", action="store_true", help="omite las pruebas de extremo a extremo (DLLM_FAST=1)")
    ap.add_argument("-j", "--jobs", type=int, default=min(4, os.cpu_count() or 1), help="módulos en paralelo")
    a = ap.parse_args()
    mods = [m.removesuffix(".py") if hasattr(str, "removesuffix") else re.sub(r"\.py$", "", m) for m in a.modules] or \
        sorted(p.stem for p in TESTS.glob("test_*.py"))
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, a.jobs)) as ex:
        res = list(ex.map(lambda im: run_module(im[1], a.fast, im[0]), enumerate(mods)))
    bad = [r for r in res if r["rc"] != 0]
    for r in sorted(res, key=lambda r: -r["secs"]):
        print(f"{'✗' if r['rc'] else '✓'} {r['name']:<28} {r['ran']:>4} tests {r['secs']:>6.1f} s"
              + (f" · {r['skipped']} omitidos" if r["skipped"] else ""))
    print(f"\n{sum(r['ran'] for r in res)} tests en {len(res)} módulos, {time.time() - t0:.0f} s"
          f"{' (rápido: sin E2E)' if a.fast else ''}" + (f" · FALLAN {len(bad)}" if bad else " · todo OK"))
    for r in bad:
        print(f"\n===== {r['name']} =====")
        print("\n".join(l for l in r["out"].splitlines() if not l.lstrip().startswith("File \"")
                        and "ResourceWarning" not in l)[-3500:])
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

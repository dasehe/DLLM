# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Terminate test processes on any system (Windows has no os.killpg or SIGKILL)."""
import os
import signal
import subprocess

SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)


def killpg(pid, sig=signal.SIGTERM):
    """Kill the process group (Unix) or the process tree (Windows, taskkill /T)."""
    if os.name == "nt":
        r = subprocess.run(["taskkill", "/T"] + (["/F"] if sig == SIGKILL else []) + ["/PID", str(pid)],
                           capture_output=True)
        if r.returncode not in (0, 128) and b"not found" in r.stderr.lower():
            raise ProcessLookupError(pid)
        return
    os.killpg(pid, sig)

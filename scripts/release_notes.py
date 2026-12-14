#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Release notes: every CHANGELOG section after the last published release, up to the current version.

    python scripts/release_notes.py VERSION [PREVIOUS_VERSION] [--changelog CHANGELOG.md]

Without a previous version only the VERSION section is included. Versions are compared numerically (0.48.10 > 0.48.9). Section headings are `## [X.Y.Z]` (`## [Unreleased]` is never included)."""
import re
import sys
from pathlib import Path


def _key(v):
    return tuple(int(x) for x in re.findall(r"\d+", v.split("-")[0])[:3])


def notes(text, version, prev=None):
    out, keep = [], False
    for line in text.splitlines():
        m = re.match(r"^## \[([^\]]+)\]", line)
        if m:
            v = m.group(1)
            try:
                keep = _key(v) <= _key(version) and (_key(v) > _key(prev) if prev else v == version)
            except (ValueError, IndexError):
                keep = False
        if keep:
            out.append(line)
    return "\n".join(out).strip() + "\n" if out else ""


def main(argv):
    path = "CHANGELOG.md"
    if "--changelog" in argv:
        i = argv.index("--changelog")
        path = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    if not argv:
        print(__doc__)
        return 2
    version = argv[0].lstrip("v")
    prev = argv[1].lstrip("v") if len(argv) > 1 and argv[1] else None
    sys.stdout.buffer.write((notes(Path(path).read_text(encoding="utf-8"), version, prev) or f"Version {version}\n").encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

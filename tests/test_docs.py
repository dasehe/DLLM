# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Documentation (English only): relative links point to files that exist and no Spanish documentation tree remains."""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def links(path):
    with open(path, encoding="utf-8") as f:
        txt = f.read()
    for m in re.finditer(r"\]\(([^)#\s]+)(#[^)]*)?\)", txt):
        u = m.group(1)
        if not re.match(r"^(https?:|mailto:)", u):
            yield u


class Docs(unittest.TestCase):
    def test_no_spanish_docs(self):
        self.assertFalse(os.path.exists(os.path.join(ROOT, "docs", "es")))
        self.assertFalse(os.path.exists(os.path.join(ROOT, "README.es.md")))

    def test_relative_links_exist(self):
        files = ["README.md", "CONTRIBUTING.md", "packaging/README-INSTALL.md"]
        files += ["docs/" + f for f in os.listdir(os.path.join(ROOT, "docs")) if f.endswith(".md")]
        broken = []
        for f in files:
            base = os.path.dirname(os.path.join(ROOT, f))
            for u in links(os.path.join(ROOT, f)):
                if not os.path.exists(os.path.normpath(os.path.join(base, u))):
                    broken.append(f"{f} -> {u}")
        self.assertEqual(broken, [])


if __name__ == "__main__":
    unittest.main()

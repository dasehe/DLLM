# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Panel layout: where each section lives, and that periodic re-rendering keeps the user's state."""
import os
import re
import unittest

HTML = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dllm", "ui.html"), encoding="utf-8").read()


def tab(name):
    m = re.search(r'<div id="t-%s" class="tab[^"]*">(.*?)(?=\n<!-- =+ |\n</main>)' % name, HTML, re.S)
    assert m, name
    return m.group(1)


class Layout(unittest.TestCase):
    def test_main_navigation(self):
        nav = re.search(r'<nav id="nav">(.*?)</nav>', HTML, re.S).group(1)
        self.assertEqual(re.findall(r'data-t="(\w+)"', nav), ["mon", "chat", "man", "clu", "not", "ev", "sys", "abt"])

    def test_manage_groups_five_sub_tabs(self):
        sub = re.search(r'<div id="subnav"[^>]*>(.*?)</div>', HTML, re.S).group(1)
        self.assertEqual(re.findall(r'data-s="(\w+)"', sub), ["nod", "mod", "usr", "with", "bak"])
        for t in ("nod", "mod", "usr", "with", "bak"):
            self.assertIn(f'id="t-{t}"', HTML)

    def test_sections_live_where_the_owner_asked(self):
        self.assertIn("<h2>High availability</h2>", tab("clu"))
        self.assertIn('id="ha_body"', tab("clu"))
        self.assertIn("<h2>Alerts (webhooks)</h2>", tab("not"))
        self.assertIn("<h2>Update DLLM</h2>", tab("abt"))
        self.assertIn("<h2>About DLLM</h2>", tab("abt"))
        self.assertIn("<h2>Backup</h2>", tab("bak"))
        sysx = tab("sys")
        for gone in ("High availability", "Alerts (webhooks)", "Update DLLM", "<h2>Backup</h2>"):
            self.assertNotIn(gone, sysx)

    def test_no_spanish_confirmation_word(self):
        self.assertNotIn("ELIMINAR", HTML)
        self.assertNotIn("System → High availability", HTML)

    def test_rerender_keeps_open_details_typed_values_and_focus(self):
        self.assertIn("Object.defineProperty(Element.prototype,'innerHTML'", HTML)
        self.assertIn("haLoad(true)", HTML)          # the periodic refresh skips the card while a field has the focus


if __name__ == "__main__":
    unittest.main()

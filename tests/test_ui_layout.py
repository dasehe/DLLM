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
        self.assertEqual(re.findall(r'data-t="(\w+)"', nav), ["home", "mon", "man", "clu", "not", "ev", "cool", "sys", "chat", "abt"])

    def test_simple_mode_shows_only_home_monitor_chat_and_about(self):
        nav = re.search(r'<nav id="nav">(.*?)</nav>', HTML, re.S).group(1)
        shown = [name for name, attrs in re.findall(r'<button data-t="(\w+)"([^>]*)>', nav) if not re.search(r'\badv\b', attrs)]
        self.assertEqual(shown, ["home", "mon", "chat", "abt"])
        self.assertIn("body.advanced .smp{display:none!important}", HTML)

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


class Panes(unittest.TestCase):
    def test_models_split_between_running_and_library(self):
        t = tab("mod")
        self.assertEqual(re.findall(r'data-p="(\w+)"', t.split('id="pn_mod"')[1].split("</div>")[0]), ["run", "lib"])
        for title, pane in (("Cluster resources", "run"), ("Load or simulate a model", "run"), ("Models in memory", "run"),
                            ("Installed models", "lib"), ("Add models", "lib")):
            m = re.search(r'<section[^>]*data-grp="mod" data-pane="(\w+)"[^>]*><h2>' + title, t)
            self.assertTrue(m and m.group(1) == pane, title)

    def test_users_in_five_parts(self):
        t = tab("usr")
        self.assertEqual(re.findall(r'<section data-grp="usr" data-pane="(\w+)"', t), ["users", "groups", "roles", "keys", "lock"])



class ConnectTab(unittest.TestCase):
    def test_settings_come_first_then_the_how_to_connect_information(self):
        t = tab("with")
        order = [t.index(x) for x in ("⚙️ Settings", "<h2>API key for apps", "<h2>Ollama-compatible API", "🔌 How to connect your apps",
                                      "<h2>Connect your app to DLLM", "<h2>How to set it up", "<h2>Available models and what they can do")]
        self.assertEqual(order, sorted(order))
        self.assertIn('id="olp_in"', t[t.index("<h2>Ollama-compatible API"):t.index("🔌 How to connect")])     # the port is a setting

    def test_snippets_never_hand_out_the_admin_key(self):
        self.assertNotIn("k=key()||'YOUR_API_KEY'", HTML)
        self.assertIn("k=APPK?'YOUR_USER_API_KEY':'dllm'", HTML)


class VisionInMonitor(unittest.TestCase):
    def test_monitor_card_shows_the_projector_memory_next_to_vram_and_ram(self):
        self.assertIn("visLine(n,'gpu')", HTML)
        self.assertIn("visLine(n,'cpu')", HTML)
        self.assertIn("Vision projector:", HTML)

    def test_node_models_reports_the_projector_on_its_gpu_node_and_on_the_local_one_for_cpu(self):
        from types import SimpleNamespace as NS
        from dllm import cl_nodes
        from dllm.orch_base import READY
        mm_gpu = {"device": "gpu", "entry": "10.0.0.2:8765#g1", "node": "vAI2", "bytes": 2 * 2**30}
        plan = {"assignments": [{"node_id": "10.0.0.2:8765", "device": "gpu", "bytes": 2**30, "layers": 5}], "mmproj": mm_gpu}
        me = NS(slots={0: NS(plan=plan, state=READY, model="m.gguf")})
        gpu_node = NS(id="10.0.0.2:8765", name="vAI2", host="10.0.0.2")
        other = NS(id="10.0.0.3:8765", name="other", host="10.0.0.3")
        out = cl_nodes.NodesMixin.node_models(me, gpu_node)
        self.assertEqual([(x.get("vision"), x["device"], x["bytes"]) for x in out], [(None, "gpu", 2**30), (True, "gpu", 2 * 2**30)])
        self.assertEqual(cl_nodes.NodesMixin.node_models(me, other), [])
        plan["mmproj"] = {"device": "cpu", "bytes": 2**30, "why": "x"}
        local = NS(id="127.0.0.1:8765", name="vW", host="127.0.0.1")
        self.assertEqual([x.get("vision") for x in cl_nodes.NodesMixin.node_models(me, local)], [True])
        self.assertEqual(cl_nodes.NodesMixin.node_models(me, other), [])


class ResetsAskFirst(unittest.TestCase):
    def test_every_reset_is_confirmed_and_defined(self):
        self.assertIn("function resetVramMargin()", HTML)
        for fn in ("resetVramMargin()", "saveNodeCfg(reset)", "saveLimits(reset)", "saveSettings(reset,reload)", "resetCal()"):
            body = HTML[HTML.index("function " + fn):][:400]
            self.assertIn("confirm(", body, fn)


if __name__ == "__main__":
    unittest.main()

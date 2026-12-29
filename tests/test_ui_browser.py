# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 dasehe and DLLM contributors
"""Real-browser walk through the panel: every tab and sub-tab must load without a single JavaScript error (an `or is not defined`
slipped into the panel once), and an opened section keeps its state across the periodic refresh.
Optional: skipped when Playwright or Chromium are not installed (`pip install playwright` and a system chromium)."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.ports import free_port  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except Exception:  # noqa: BLE001
    sync_playwright = None
CHROME = os.environ.get("DLLM_TEST_CHROMIUM") or shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")


@unittest.skipIf(sync_playwright is None or not CHROME, "needs Playwright and a Chromium binary")
class Browser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.port = free_port()
        env = dict(os.environ, DLLM_HOME=os.path.join(cls.tmp, "home"), DLLM_INSECURE_NO_LOGIN="1", DLLM_NO_FIREWALL="1", DLLM_VIP_DRYRUN="1",
                   DLLM_LANG="en", PYTHONPATH=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        cls.proc = subprocess.Popen([sys.executable, "-m", "dllm", "up", "--secret", "browser-test-secret", "--models-dir", os.path.join(cls.tmp, "models"),
                                     "--port", str(cls.port), "--beacon-port", str(free_port()), "--host", "127.0.0.1", "--ollama-port", "0"],
                                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(60):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.port}/", timeout=1)
                break
            except OSError:
                time.sleep(0.5)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(10)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def page(self, p, advanced=True):
        b = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        pg = b.new_page(viewport={"width": 1300, "height": 900})
        self.errors = []
        pg.on("pageerror", lambda e: self.errors.append(str(e)))
        pg.goto(f"http://127.0.0.1:{self.port}/")
        pg.wait_for_timeout(1500)
        if advanced:          # most tests look at pages that the simple view (the default) does not show
            pg.check("#advsw")
            pg.wait_for_timeout(300)
        return b, pg

    def test_simple_mode_is_the_default_and_advanced_brings_the_rest_back(self):
        with sync_playwright() as p:
            b, pg = self.page(p, advanced=False)
            shown = lambda: pg.evaluate("[...document.querySelectorAll('#nav button')].filter(b=>b.offsetParent).map(b=>b.dataset.t)")
            self.assertEqual(shown(), ["home", "mon", "chat", "abt"])
            self.assertTrue(pg.locator("#t-home").is_visible())
            pg.click('#nav button[data-t="mon"]')
            self.assertTrue(pg.locator("#t-mon").is_visible())
            pg.click('#nav button[data-t="chat"]')
            self.assertFalse(pg.locator("#term_sec").is_visible())
            pg.check("#advsw")
            self.assertNotIn("home", shown())
            self.assertIn("sys", shown())
            pg.uncheck("#advsw")
            self.assertEqual(shown(), ["home", "mon", "chat", "abt"])
            b.close()
        self.assertEqual(self.errors, [])

    def test_simple_mode_context_choices(self):
        """Sizes below the model limit, the model maximum and the largest that fits (checked, not just the estimate)."""
        with sync_playwright() as p:
            b, pg = self.page(p, advanced=False)
            asked = []

            def plan(route):
                ctx = route.request.post_data_json["ctx"]
                asked.append(ctx)
                route.fulfill(json={"ok": ctx <= 20000, "max_ctx": 24576, "assignments": [{"device": "gpu"}]})
            pg.route("**/api/plan", plan)
            pg.route("**/api/models", lambda r: r.fulfill(json=[{"name": "m", "size": 1, "ctx_train": 40960, "settings": {}}]))
            pg.evaluate("show('home')")
            pg.wait_for_timeout(2500)
            values = pg.eval_on_selector_all("#hm_ctx0 option", "o=>o.map(x=>x.value)")
            self.assertEqual(values, ["4096", "8192", "16384", "32768", "40960", "max"])
            pg.click("#hm_models .hm_m > summary")
            pg.select_option("#hm_ctx0", "max")
            pg.wait_for_timeout(1500)
            self.assertIn("19.", pg.inner_text("#hm_fit0"))          # 24576 did not fit: lowered until it did
            self.assertFalse(pg.locator("#hm_b0").is_disabled())
            pg.select_option("#hm_ctx0", "40960")
            pg.wait_for_timeout(800)
            self.assertTrue(pg.locator("#hm_b0").is_disabled())
            pg.evaluate("HSIG='';hmRender()")                        # a refresh keeps the choice
            pg.wait_for_timeout(800)
            self.assertEqual(pg.input_value("#hm_ctx0"), "40960")
            b.close()
        self.assertEqual(self.errors, [])

    def test_simple_mode_slots_and_pinning(self):
        """A pinned main model is not replaced by default; computers can be chosen (even if off) and the pin toggled."""
        G = 1 << 30
        node = lambda i, gpu, up: {"id": i, "name": i, "host": i, "up": up, "ram_total": 16 * G, "cores": 8, "settings": {}, "limits": {},
                                   "gpu": {"name": "g", "total": 8 * G} if gpu else None, "info": {}}
        with sync_playwright() as p:
            b, pg = self.page(p, advanced=False)
            sent, pins = [], []
            slots = [{"slot": 0, "model": "small", "state": "READY", "pinned": True, "ctx": 4096, "targets": None, "assignments": []}]

            def state(route):
                j = route.fetch().json()
                j["nodes"], j["slots"], j["jobs"] = [node("pc", False, True), node("gpubox", True, False)], slots, {}
                route.fulfill(json=j)

            def take(route, box):
                box.append(route.request.post_data_json)
                route.fulfill(status=202, json={"accepted": True})
            pg.route("**/api/state", state)
            pg.route("**/api/load", lambda r: take(r, sent))
            pg.route("**/api/slot/pin", lambda r: take(r, pins))
            pg.route("**/api/plan", lambda r: r.fulfill(json={"ok": True, "assignments": []}))
            pg.route("**/api/models", lambda r: r.fulfill(json=[{"name": "small", "size": G, "ctx_train": 8192, "settings": {}},
                                                              {"name": "big", "size": 9 * G, "ctx_train": 8192, "settings": {}}]))
            pg.wait_for_timeout(2500)
            pg.evaluate("show('home')")
            pg.wait_for_function("document.querySelector('#hm_now').innerText.includes('small') && !!document.querySelector('#hm_slot1')", timeout=15000)
            self.assertFalse(pg.locator("#hm_b1").is_visible())               # folded: one line per model
            pg.click("#hm_models .hm_m:nth-child(2) > summary")
            self.assertEqual(pg.input_value("#hm_slot1"), "new")
            pg.click("#hm_models .hm_m:nth-child(2) .hm_pc summary")
            pg.check('#hm_models .hm_m:nth-child(2) input[value="gpubox"]')
            self.assertIn("Will wait for gpubox", pg.inner_text("#hm_fit1"))
            pg.wait_for_timeout(4500)                                        # the refresh keeps the choices
            pg.click("#hm_b1")
            pg.wait_for_timeout(1000)
            self.assertEqual([(x["model"], x["slot"], x["pinned"], x["targets"]) for x in sent],
                             [("big", "new", True, [{"node": "gpubox", "device": "auto"}])])
            pg.uncheck('#hm_now input[type="checkbox"]')
            pg.wait_for_timeout(1000)
            self.assertEqual(pins, [{"slot": 0, "pinned": False}])
            slots.append({"slot": 1, "model": "big", "state": "ERROR", "pinned": True, "ctx": 4096, "error": "does not fit",
                          "targets": [{"node": "gpubox", "device": "gpu"}], "waiting": ["gpubox"], "assignments": []})
            pg.wait_for_function("document.querySelector('#hm_now').innerText.includes('Waiting for')", timeout=15000)
            now = pg.inner_text("#hm_now")
            self.assertIn("Slot 1", now)
            self.assertNotIn("does not fit", now)
            self.assertNotEqual(pg.inner_text("#state"), "ERROR")
            b.close()
        self.assertEqual(self.errors, [])

    def test_a_paused_computer_is_announced_on_every_page(self):
        with sync_playwright() as p:
            b, pg = self.page(p, advanced=False)
            node = {"id": "n1", "name": "gpubox", "host": "n1", "up": True, "ram_total": 1 << 30, "cores": 4, "limits": {}, "settings": {"enabled": False}}
            sent = []

            def state(route):
                j = route.fetch().json()
                j["nodes"] = [node]
                route.fulfill(json=j)

            def settings(route):
                sent.append(route.request.post_data_json)
                node["settings"] = {}
                route.fulfill(json={"ok": True})
            pg.route("**/api/state", state)
            pg.route("**/api/node/settings", settings)
            pg.wait_for_function("document.querySelector('#pausebar').innerText.includes('gpubox')", timeout=15000)
            pg.click('#nav button[data-t="chat"]')
            self.assertTrue(pg.locator("#pausebar").is_visible())
            pg.click("#pausebar button")
            pg.wait_for_function("document.querySelector('#pausebar').classList.contains('hide')", timeout=15000)
            self.assertEqual(sent, [{"node": "n1", "enabled": True}])
            b.close()
        self.assertEqual(self.errors, [])

    def test_every_tab_loads_without_javascript_errors(self):
        with sync_playwright() as p:
            b, pg = self.page(p)
            pg.check("#advsw") if pg.locator("#advsw").count() else None      # advanced mode shows more fields
            for t in ("mon", "chat", "clu", "not", "ev", "sys", "abt"):
                pg.click(f'#nav button[data-t="{t}"]')
                pg.wait_for_timeout(700)
                self.assertTrue(pg.locator(f"#t-{t}").is_visible(), t)
            pg.click('#nav button[data-t="man"]')
            for s in ("nod", "mod", "usr", "with", "bak"):
                pg.click(f'#subnav button[data-s="{s}"]')
                pg.wait_for_timeout(900)
                self.assertTrue(pg.locator(f"#t-{s}").is_visible(), s)
            pg.wait_for_timeout(2500)           # a few periodic refreshes
            b.close()
        self.assertEqual(self.errors, [])

    def test_network_access_card_shows_where_the_panel_listens_and_the_choices(self):
        with sync_playwright() as p:
            b, pg = self.page(p)
            pg.click('#nav button[data-t="man"]')
            pg.click('#subnav button[data-s="with"]')
            pg.wait_for_timeout(1500)
            self.assertTrue(pg.locator("#con_net").is_visible())
            self.assertIn(f"127.0.0.1:{self.port}", pg.inner_text("#net_cur"))
            self.assertEqual(pg.locator('input[name="net_mode"]').count(), 3)
            self.assertTrue(pg.locator('input[name="net_mode"][value="local"]').is_checked())     # the test orchestrator listens on loopback
            b.close()
        self.assertEqual(self.errors, [])

    def test_open_section_and_typed_text_survive_the_refresh(self):
        with sync_playwright() as p:
            b, pg = self.page(p)
            pg.click('#nav button[data-t="clu"]')
            pg.wait_for_timeout(1500)
            pg.fill("#ha_cname", "typing")
            pg.focus("#ha_cname")
            pg.wait_for_timeout(13000)           # two cycles of the 6 s refresh
            self.assertEqual(pg.input_value("#ha_cname"), "typing")
            self.assertEqual(pg.evaluate("document.activeElement.id"), "ha_cname")
            self.assertEqual(pg.locator("#ha_body details").count(), 0)     # no «delete the cluster» when there is no cluster
            b.close()
        self.assertEqual(self.errors, [])

    def test_selected_text_is_not_replaced_by_the_refresh(self):
        with sync_playwright() as p:
            b, pg = self.page(p)
            pg.evaluate("""()=>{const d=document.createElement('div');d.id='seltest';document.body.appendChild(d);d.innerHTML='<p id="p1">copy this text</p>';
                const r=document.createRange();r.selectNodeContents(document.getElementById('p1'));getSelection().removeAllRanges();getSelection().addRange(r);
                d.innerHTML='<p id="p2">new content</p>'}""")
            self.assertEqual(pg.evaluate("document.getElementById('p1')!==null"), True)       # frozen while selected
            pg.evaluate("getSelection().removeAllRanges()")
            pg.wait_for_timeout(300)
            self.assertEqual(pg.evaluate("document.getElementById('p2')!==null"), True)       # applied when the selection is gone
            b.close()
        self.assertEqual(self.errors, [])

    def test_chat_survives_a_reload_and_pops_out_into_its_own_window(self):
        with sync_playwright() as p:
            b, pg = self.page(p)
            pg.click('#nav button[data-t="chat"]')
            pg.evaluate("""()=>{const c=CH[CA];c.hist.push({role:'user',content:'hello'},{role:'assistant',content:'hi there'});
                c.stats.push({text:'m · 5.0 tok/s'});chatTabs()}""")
            pg.reload()
            pg.wait_for_timeout(1500)
            pg.click('#nav button[data-t="chat"]')
            self.assertIn("hi there", pg.locator("#chatwrap").inner_text())
            self.assertIn("5.0 tok/s", pg.locator("#chatwrap").inner_text())
            with pg.context.expect_page() as info:
                pg.click("#chat_pop")
            pop = info.value
            pop.on("pageerror", lambda e: self.errors.append(str(e)))
            pop.wait_for_load_state()
            pop.wait_for_timeout(1500)
            self.assertIn("hi there", pop.locator("#chatwrap").inner_text())
            self.assertFalse(pop.locator("header").is_visible())          # only the chat is shown
            self.assertEqual(pg.evaluate("CH[CA].hist.length"), 0)        # it moved out of the main page
            pop.reload()
            pop.wait_for_timeout(1500)
            self.assertIn("hi there", pop.locator("#chatwrap").inner_text())     # and the window keeps it on reload
            b.close()
        self.assertEqual(self.errors, [])

    def test_network_classification_is_in_system_with_the_quick_test(self):
        with sync_playwright() as p:
            b, pg = self.page(p)
            pg.click('#nav button[data-t="sys"]')
            pg.wait_for_timeout(800)
            self.assertTrue(pg.locator("#t-sys #netcls #benchbtn").is_visible())
            self.assertEqual(pg.locator("#t-nod #benchbtn").count(), 0)
            b.close()
        self.assertEqual(self.errors, [])

    def test_vision_projector_is_a_separate_hatched_segment_with_an_explanation(self):
        plan = {"model": "m", "need_bytes": 3 * 2**30, "kv_bytes": 2**26, "ok": True, "est_tok_s": 10,
                "mmproj": {"device": "gpu", "node": "n1", "bytes": 2 * 2**30},
                "assignments": [{"name": "n1", "device": "gpu", "gidx": 0, "share": 1.0, "bytes": 2**30, "layers": 10, "backend": "cuda"}]}
        with sync_playwright() as p:
            b, pg = self.page(p)
            pg.evaluate("p=>renderPlan(p)", plan)
            self.assertEqual(pg.locator("#plan .bar .vis").count(), 1)
            self.assertIn("Vision 2.0 GiB", pg.locator("#plan .bar .vis").inner_text())
            self.assertIn("reserves 2.0 GiB of the GPU memory of n1", pg.locator("#plan .infobox").inner_text())
            self.assertIn("Vision projector", pg.locator("#plan table").inner_text())
            plan.pop("mmproj")
            pg.evaluate("p=>renderPlan(p)", plan)
            self.assertEqual(pg.locator("#plan .bar .vis").count(), 0)
            b.close()
        self.assertEqual(self.errors, [])

    def test_https_from_the_panel_try_keep_and_roll_back(self):
        with sync_playwright() as p:
            b = p.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
            ctx = b.new_context(ignore_https_errors=True, viewport={"width": 1100, "height": 900})
            pg = ctx.new_page()
            errs = []
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.goto(f"http://127.0.0.1:{self.port}/#sys")
            pg.wait_for_timeout(1500)
            pg.fill("#tls_secs", "60")
            pg.click("text=Apply and test")
            pg.wait_for_timeout(1500)
            keep = pg.locator("#tls_trial button:has-text('Keep HTTPS')")
            self.assertTrue(keep.is_disabled())                    # no browser has connected over HTTPS yet
            other = ctx.new_page()
            other.goto(f"https://127.0.0.1:{self.port}/#sys")      # a real TLS handshake from a browser
            other.wait_for_timeout(2500)
            pg.wait_for_timeout(1500)
            self.assertFalse(keep.is_disabled())
            keep.click()
            pg.wait_for_timeout(1500)
            self.assertIn("enabled", pg.locator("#tls_st").inner_text())
            pg.fill("#tls_secs", "60")
            pg.click("text=Apply and test")
            pg.wait_for_timeout(1500)
            pg.click("#tls_trial button:has-text('Roll back now')")
            pg.wait_for_timeout(1500)
            self.assertTrue(pg.locator("#tls_form").is_visible())
            self.assertIn("enabled", pg.locator("#tls_st").inner_text())    # rolled back to the one that was kept
            b.close()
        self.assertEqual(errs, [])


if __name__ == "__main__":
    unittest.main()

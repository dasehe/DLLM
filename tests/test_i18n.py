# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Language support: English is built in; other languages are translation files that DLLM downloads on request."""
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dllm import i18n  # noqa: E402

ES = {
    "Nodes": "Nodos",
    "node {0} back online": "nodo {0} de nuevo en línea",
    "{0} of {1} loaded": "{1} cargados de {0}",
    "the model does not fit in memory": "el modelo no cabe en memoria",
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"DLLM_I18N_DIR": str(self.dir / "i18n"), "DLLM_LANG": "en", "DLLM_HOME": str(self.dir / "home")})
        self.env.start()
        i18n._CACHE.clear()
        i18n._TPL.clear()

    def tearDown(self):
        self.env.stop()
        i18n._CACHE.clear()
        i18n._TPL.clear()
        self.tmp.cleanup()

    def install(self, d=None):
        f = self.dir / "es.json"
        f.write_text(json.dumps(d or ES, ensure_ascii=False), encoding="utf-8")
        return f


class Translate(Base):
    def test_english_and_missing_translation_are_left_alone(self):
        self.assertEqual(i18n.tr("Nodes", "en"), "Nodes")
        self.assertEqual(i18n.tr("Nodes", "es"), "Nodes")            # not downloaded yet
        self.assertFalse(i18n.available("es"))
        self.assertTrue(i18n.available("en"))

    def test_exact_template_and_fragment(self):
        f = self.install()
        ok, msg = i18n.import_file("es", f)
        self.assertTrue(ok, msg)
        self.assertEqual(i18n.tr("Nodes", "es"), "Nodos")
        self.assertEqual(i18n.tr("node vAI1 back online", "es"), "nodo vAI1 de nuevo en línea")
        self.assertEqual(i18n.tr("3 of 7 loaded", "es"), "7 cargados de 3")                    # the template reorders the values
        self.assertEqual(i18n.tr("Error: the model does not fit in memory (6 GiB)", "es"), "Error: el modelo no cabe en memoria (6 GiB)")
        self.assertEqual(i18n.tr("· node vAI1 back online", "es"), "· nodo vAI1 de nuevo en línea")
        self.assertEqual(i18n.tr("something unknown", "es"), "something unknown")

    def test_language_selection(self):
        self.assertEqual(i18n.lang(), "en")
        with mock.patch.dict(os.environ, {"DLLM_LANG": "es"}):
            self.assertEqual(i18n.lang(), "es")
        with mock.patch.dict(os.environ, {"DLLM_LANG": "xx"}):
            self.assertEqual(i18n.lang(), "en")
        self.assertEqual(i18n.request_lang({"X-DLLM-Lang": "es"}), "es")
        self.assertEqual(i18n.request_lang({}, "lang=es"), "es")
        self.assertEqual(i18n.request_lang({"X-DLLM-Lang": "fr"}), "en")

    def test_api_errors(self):
        i18n.import_file("es", self.install())
        self.assertEqual(i18n.tr_error({"error": "Nodes"}, "es"), {"error": "Nodos"})
        self.assertEqual(i18n.tr_error({"error": {"message": "Nodes", "code": 1}}, "es"), {"error": {"message": "Nodos", "code": 1}})
        self.assertEqual(i18n.tr_error({"error": "Nodes"}, "en"), {"error": "Nodes"})
        self.assertEqual(i18n.tr_error({"ok": True}, "es"), {"ok": True})

    def test_terminal_stream_translates_only_when_not_english(self):
        i18n.import_file("es", self.install())
        raw = io.StringIO()
        st = i18n._TrStream(raw)
        st.write("Nodes\n")
        with mock.patch.dict(os.environ, {"DLLM_LANG": "es"}):
            st.write("Nodes\n")
            st.write('{"a": "Nodes"}\n')                 # JSON is left as it is
        self.assertEqual(raw.getvalue(), 'Nodes\nNodos\n{"a": "Nodes"}\n')

    def test_page_gets_the_dictionary_only_when_installed(self):
        page = "<head><!--I18N--></head>"
        self.assertIn("window.__I18N_HAVE=false", i18n.inject(page))
        i18n.import_file("es", self.install())
        out = i18n.inject(page)
        self.assertIn("window.__I18N_HAVE=true", out)
        self.assertIn("Nodos", out)


class Download(Base):
    def test_download_from_a_file_url_and_refresh_marker(self):
        f = self.install()
        ok, msg = i18n.download("es", source=f.as_uri())
        self.assertTrue(ok, msg)
        self.assertEqual(i18n.tr("Nodes", "es"), "Nodos")
        self.assertFalse(i18n.stale("es"))
        (self.dir / "i18n" / "es.version").write_text("0.0.1")
        self.assertTrue(i18n.stale("es"))

    def test_rejects_invalid_files(self):
        bad = self.dir / "bad.json"
        for content in ("not json", "[1, 2]", '{"a": 1}', "{}"):
            bad.write_text(content)
            ok, _msg = i18n.import_file("es", bad)
            self.assertFalse(ok, content)
        self.assertFalse(i18n.available("es"))
        big = self.dir / "big.json"
        big.write_bytes(b" " * (i18n.MAX_BYTES + 1))
        self.assertFalse(i18n.import_file("es", big)[0])
        self.assertFalse(i18n.import_file("es", self.dir / "missing.json")[0])

    def test_only_https_and_known_languages(self):
        with mock.patch.dict(os.environ, {"DLLM_I18N_DIR": ""}):
            os.environ.pop("DLLM_I18N_DIR")
            self.assertFalse(i18n.download("es", source="http://example.org/es.json")[0])
        self.assertFalse(i18n.download("xx")[0])
        self.assertFalse(i18n.download("en")[0])

    def test_url_follows_release_or_main(self):
        with mock.patch("dllm.is_release", return_value=False):
            self.assertTrue(i18n.url("es").endswith("/main/translations/es.json"))
        with mock.patch("dllm.is_release", return_value=True):
            self.assertIn("/v", i18n.url("es"))

    def test_ensure_asks_before_downloading(self):
        asked = []
        ok, msg = i18n.ensure("es", ask=None)
        self.assertFalse(ok)
        ok, _ = i18n.ensure("es", ask=lambda q: asked.append(q) or False)
        self.assertFalse(ok)
        self.assertEqual(len(asked), 1)
        with mock.patch.object(i18n, "download", return_value=(True, "ok")) as dl:
            ok, _ = i18n.ensure("es", ask=lambda q: True)
            self.assertTrue(ok)
            dl.assert_called_once_with("es")
        self.assertEqual(i18n.ensure("en", ask=None), (True, ""))


if __name__ == "__main__":
    unittest.main()

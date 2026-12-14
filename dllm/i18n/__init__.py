# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Interface languages. DLLM is written in English; other languages are optional translation files that DLLM downloads on request.

- English is built in and is the default. Spanish (Spain) is a single JSON file `translations/es.json` of the project repository: the first
  time it is chosen DLLM asks, downloads it (from the tag of the running release, or from `main` on a development version) and stores it in
  `<config>/i18n/es.json`; it is refreshed after every DLLM update. Anything without a translation is shown in English.
- A translation file is a flat JSON object {English text: translated text}. Keys with `{0}`, `{1}`… are sentence templates (values inside);
  the rest are exact texts or fragments (keys of 5+ characters with a space are also replaced inside longer messages).
- `DLLM_I18N_DIR` points to another folder with the files (tests, offline installs: copy `es.json` there or use `dllm lang --import`).
Standard library only."""
import json
import os
import re
import sys
import threading
import time
import urllib.request
from pathlib import Path

LANGS = {"en": "English", "es": "Español (España)"}
DEFAULT = "en"
REPO = "dasehe/DLLM"
MAX_BYTES = 4 << 20
_CACHE = {}
_PINNED = None


def folder():
    d = os.environ.get("DLLM_I18N_DIR")
    if d:
        return Path(d)
    from .. import config
    return config.home() / "i18n"


def _file(lang):
    return folder() / f"{lang}.json"


def _valid(obj):
    return isinstance(obj, dict) and obj and all(isinstance(k, str) and isinstance(v, str) for k, v in obj.items())


def dictionary(lang):
    """Translations of a language ({} for English or when the file has not been downloaded)."""
    if lang == "en" or lang not in LANGS:
        return {}
    p = _file(lang)
    try:
        m = p.stat().st_mtime_ns
    except OSError:
        return {}
    c = _CACHE.get(lang)
    if not c or c[0] != m:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        _CACHE[lang] = c = (m, d if _valid(d) else {}, None)
        _CACHE.pop(("tpl", lang), None)
    return c[1]


def signature():
    """Changes whenever an installed translation changes (pages that cache their HTML use it)."""
    try:
        return _file("es").stat().st_mtime_ns
    except OSError:
        return 0


def available(lang):
    return lang == "en" or bool(dictionary(lang))


def url(lang):
    if os.environ.get("DLLM_I18N_URL"):          # a mirror or a local copy (tests, closed networks)
        return os.environ["DLLM_I18N_URL"].replace("{lang}", lang)
    from .. import __version__, is_release
    ref = f"v{__version__}" if is_release() else "main"
    return f"https://raw.githubusercontent.com/{REPO}/{ref}/translations/{lang}.json"


def _store(lang, raw):
    """Validates a translation file and stores it atomically. (ok, message)"""
    from .. import __version__
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return False, "the translation file is not valid JSON"
    if not _valid(obj):
        return False, "the translation file must be a JSON object of texts"
    d = folder()
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"{lang}.json.tmp"
    tmp.write_bytes(raw)
    os.replace(tmp, _file(lang))
    (d / f"{lang}.version").write_text(__version__, encoding="utf-8")
    _CACHE.pop(lang, None)
    return True, f"{len(obj)} texts"


def download(lang="es", source=None, timeout=20):
    """Downloads the translation file of `lang` from the project repository. (ok, message)"""
    if lang not in LANGS or lang == "en":
        return False, "unknown language"
    src = source or url(lang)
    if not src.startswith(("https://", "file://")):
        return False, "the translation must come from HTTPS"
    try:
        with urllib.request.urlopen(urllib.request.Request(src, headers={"User-Agent": "dllm"}), timeout=timeout) as r:
            raw = r.read(MAX_BYTES + 1)
    except Exception as e:
        return False, f"could not download the translation ({e})"
    if len(raw) > MAX_BYTES:
        return False, "the translation file is too large"
    return _store(lang, raw)


def import_file(lang, path):
    """Installs a translation file from disk (no Internet). (ok, message)"""
    try:
        raw = Path(path).read_bytes()
    except OSError as e:
        return False, f"could not read the file ({e})"
    if len(raw) > MAX_BYTES:
        return False, "the translation file is too large"
    return _store(lang, raw)


def stale(lang):
    from .. import __version__
    try:
        return (folder() / f"{lang}.version").read_text(encoding="utf-8").strip() != __version__
    except OSError:
        return True


def refresh_in_background():
    """After a DLLM update the translation is refreshed (silently; offline it simply stays as it was)."""
    for lang in LANGS:
        if lang != "en" and dictionary(lang) and stale(lang):
            threading.Thread(target=download, args=(lang,), daemon=True, name="i18n-refresh").start()


def ensure(lang, ask=None):
    """Makes the translation of `lang` available, asking first (`ask(question) -> bool`; no `ask` = do not download). (ok, message)"""
    if available(lang):
        return True, ""
    if ask is None or not ask(f"The {LANGS.get(lang, lang)} translation is not installed. Download it from the DLLM repository on GitHub?"):
        return False, "translation not installed: showing English"
    return download(lang)


def inject(html):
    """Embeds the translation of the chosen language (if downloaded) and the page translator (marker <!--I18N--> in <head>)."""
    import pkgutil
    js = pkgutil.get_data("dllm", "i18n/runtime.js").decode("utf-8")
    data = json.dumps(dictionary("es"), ensure_ascii=False).replace("</", "<\\/")
    have = "true" if dictionary("es") else "false"
    return html.replace("<!--I18N-->", f"<script>window.__I18N={data};window.__I18N_HAVE={have};</script><script>{js}</script>", 1)


def lang():
    """Language of the terminal and of the server messages: DLLM_LANG (en|es), else `lang` of config.json, else English."""
    v = (os.environ.get("DLLM_LANG") or "").lower()[:2]
    if v in LANGS:
        return v
    if _PINNED:  # pinned by preload(): config.json may be gone (uninstall)
        return _PINNED
    try:
        from .. import config
        v = ((config.load() or {}).get("lang") or "").lower()[:2]
    except Exception:
        v = ""
    return v if v in LANGS else DEFAULT


_TPL = {}
_KEYS = {}
_BULLET = re.compile(r"^([·•✓✗!*-]+\s+)(.+)$", re.S)


def _tables(lang):
    d = dictionary(lang)
    key = (lang, id(d))
    if key not in _TPL:
        _TPL.clear()
        _KEYS.clear()
        tpl = []
        for src, dst in d.items():
            if re.search(r"\{\d+\}", src):
                parts = re.split(r"\{(\d+)\}", src)
                rx, order = "", []
                for i, part in enumerate(parts):
                    if i % 2:
                        order.append(int(part))
                        rx += "(.+?)"
                    else:
                        rx += re.escape(part)
                tpl.append((re.compile("^" + rx + "$", re.S), dst, order))
        _TPL[key] = tpl
        _KEYS[key] = sorted((k for k in d if len(k) >= 5 and " " in k.strip() and not re.search(r"\{\d+\}", k)), key=len, reverse=True)
    return _TPL[key], _KEYS[key]


def _fill(m, dst, order, lng, depth):
    vals = {n: m.group(i + 1) for i, n in enumerate(order)}
    return re.sub(r"\{(\d+)\}", lambda x: _value(vals.get(int(x.group(1)), x.group(0)), lng, depth), dst)


def _value(v, lng, depth):
    return tr(v, lng, depth + 1) if depth < 2 and re.search(r"[A-Za-z]{2}", v) else v


def tr(text, to=None, _depth=0):
    """Translates an English message into the chosen language (exact text, sentence template, known fragments); English stays as it is."""
    lng = to or lang()
    if lng == "en" or not isinstance(text, str) or not text.strip():
        return text
    d = dictionary(lng)
    if not d:
        return text
    t = text.strip()
    if t in d:
        return text.replace(t, d[t])
    c = " ".join(t.split())
    if c in d:
        return text.replace(t, d[c])
    if not re.search(r"[A-Za-z]{2}", t):
        return text
    tpl, keys = _tables(lng)
    for rx, dst, order in tpl:
        m = rx.match(t) or (rx.match(c) if c != t else None)
        if m:
            return text.replace(t, _fill(m, dst, order, lng, _depth))
    b = _BULLET.match(t)
    if b and _depth < 2:
        inner = tr(b.group(2), lng, _depth + 1)
        if inner != b.group(2):
            return text.replace(t, b.group(1) + inner)
    out = c if "\n" in t else t
    base = out
    for k in keys:
        if k in out:
            out = out.replace(k, d[k])
    return text if out == base else text.replace(t, out)


# JSON output (left as it is); a wizard step (“[3/6] ✓ …”) is not
_JSON = re.compile(r'\s*(\{|\[\s*(\]|[\[{"]|-?\d+(\.\d+)?\s*[,\]]|true|false|null))')


class _TrStream:
    """Wraps stdout/stderr so that the terminal comes out in the chosen language without touching every print()."""

    def __init__(self, raw):
        self._raw = raw

    def write(self, s):
        # line by line: a multi-line text (a menu) must not be joined into one line; and according to the language of each moment
        if s and s.strip() and lang() != "en" and not _JSON.match(s) and "DLLM1-" not in s:
            try:
                s = "".join(tr(x) if x.strip() else x for x in s.splitlines(True))
            except Exception:  # translating must never prevent writing (e.g. if the .pyz is gone)
                pass
        return self._raw.write(s)

    def __getattr__(self, name):
        return getattr(self._raw, name)


def preload():
    """Loads the dictionaries now and pins the language. For the uninstaller: it deletes dllm.pyz (and config.json) itself, and afterwards
    it could no longer read them to translate what it shows."""
    global _PINNED
    _PINNED = lang()  # without touching the process environment (child processes and tests would inherit the value)
    try:
        tr("zz preparing the translation zz", _PINNED)
    except Exception:
        pass


def install_terminal(always=False):
    """Translates the terminal when the language is not English. `always`: wrap even if it is English now (the language is chosen later)."""
    if (always or lang() != "en") and not isinstance(sys.stdout, _TrStream):
        import argparse  # the help is split into lines: it is translated before being laid out
        gh, ft = argparse.HelpFormatter._get_help_string, argparse.HelpFormatter._format_text
        loc = lambda t: tr(t) if lang() != "en" else t
        argparse.HelpFormatter._get_help_string = lambda self, a: loc(gh(self, a))
        argparse.HelpFormatter._format_text = lambda self, t: ft(self, loc(t))
        if sys.stdout is not None:
            sys.stdout = _TrStream(sys.stdout)
        if sys.stderr is not None:
            sys.stderr = _TrStream(sys.stderr)


def request_lang(headers, query=""):
    """Language asked for by an HTTP client: X-DLLM-Lang header (sent by the panel), ?lang= or the server's."""
    v = ((headers.get("X-DLLM-Lang") if headers else "") or "").lower()[:2]
    if v not in LANGS and "lang=" in (query or ""):
        v = query.split("lang=", 1)[1][:2].lower()
    return v if v in LANGS else lang()


def tr_error(obj, to):
    """Translates the error field of a JSON answer ({"error": "..."} or {"error": {"message": "..."}})."""
    if to == "en" or not isinstance(obj, dict) or "error" not in obj:
        return obj
    e = obj["error"]
    if isinstance(e, str):
        return dict(obj, error=tr(e, to))
    if isinstance(e, dict) and isinstance(e.get("message"), str):
        return dict(obj, error=dict(e, message=tr(e["message"], to)))
    return obj

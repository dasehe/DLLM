/* SPDX-License-Identifier: AGPL-3.0-or-later · Copyright (C) 2026 David Serrano Hernando and DLLM contributors
   Page translator: the pages are written in English; when another language is chosen (and its translation file has been
   downloaded) the DOM texts are replaced with window.__I18N ({English text: translation}). Elements with class="notr"
   (chat, user logs, code) are left alone. */
(function () {
  var D = window.__I18N || {}, KEYS = null, HAVE = !!window.__I18N_HAVE;
  // sentence templates (values inside): {"node {0} back online": "nodo {0} de nuevo en línea"}
  var TPL = Object.keys(D).filter(function (k) { return /\{\d+\}/.test(k); }).map(function (src) {
    var parts = src.split(/\{(\d+)\}/), rx = '', order = [];
    for (var i = 0; i < parts.length; i++) {
      if (i % 2) { order.push(+parts[i]); rx += '([\\s\\S]+?)'; }
      else rx += parts[i].replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    }
    return [new RegExp('^' + rx + '$'), D[src], order];
  });
  function getLang() {
    try {
      var q = new URLSearchParams(location.search).get('lang');
      if (q === 'en' || q === 'es') { localStorage.setItem('dllm_lang', q); return q; }
      return localStorage.getItem('dllm_lang') || 'en';
    } catch (e) { return 'en'; }
  }
  var LANG = getLang();
  window.DLLM_LANG = LANG;
  document.documentElement.lang = LANG === 'es' ? 'es-ES' : 'en';
  function setAndReload(l) { try { localStorage.setItem('dllm_lang', l); } catch (e) {} location.reload(); }
  // choosing another language: if its translation is not installed yet, ask and download it from the project repository
  window.setLang = function (l) {
    if (l === 'en' || HAVE) return setAndReload(l);
    if (!window.confirm('The Spanish translation is not installed. Download it from the DLLM repository on GitHub (dasehe/DLLM)?')) { sel(); return; }
    var a = window.I18N_AUTH ? window.I18N_AUTH() : { headers: {}, q: '' };
    fetch('/api/i18n/download' + a.q, { method: 'POST', headers: Object.assign({ 'Content-Type': 'application/json' }, a.headers), body: JSON.stringify({ lang: l }) })
      .then(function (r) { return r.json(); })
      .then(function (r) { if (r.ok) setAndReload(l); else { window.alert(r.error || 'Could not download the translation'); sel(); } })
      .catch(function () { window.alert('Could not download the translation'); sel(); });
  };
  // loose text for the JS code (alert, confirm, hand-built messages)
  window.L = function (s) { return LANG !== 'en' && HAVE ? String(s).split('\n').map(function (x) { return tr(x); }).join('\n') : s; };  // keeps line breaks
  function sel() { var s = document.getElementById('langsel'); if (s) s.value = LANG; }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', sel); else sel();
  if (LANG === 'en' || !HAVE) return;

  function keys() {  // keys for partial replacement (texts with values inside): longest first
    if (!KEYS) KEYS = Object.keys(D).filter(function (k) { return k.length >= 5 && /\s/.test(k.trim()) && !/\{\d+\}/.test(k); })
      .sort(function (a, b) { return b.length - a.length; });
    return KEYS;
  }
  function fill(m, dst, order, depth) {
    var vals = {};
    for (var i = 0; i < order.length; i++) vals[order[i]] = m[i + 1];
    return dst.replace(/\{(\d+)\}/g, function (x, n) {
      var v = vals[n]; if (v == null) return x;
      return depth < 2 && /[a-z]{2}/i.test(v) ? tr(v, depth + 1) : v;
    });
  }
  function tr(s, depth) {
    var t = s.trim();
    if (!t) return s;
    if (Object.prototype.hasOwnProperty.call(D, t)) return s.replace(t, D[t]);
    var c = t.replace(/\s+/g, ' ');  // HTML collapses spaces and line breaks; so does the dictionary
    if (c !== t && Object.prototype.hasOwnProperty.call(D, c)) return s.replace(t, D[c]);
    if (!/[a-z]{2}/i.test(t)) return s;
    for (var p = 0; p < TPL.length; p++) {
      var m = TPL[p][0].exec(t) || (c !== t ? TPL[p][0].exec(c) : null);
      if (m) return s.replace(t, fill(m, TPL[p][1], TPL[p][2], depth || 0));
    }
    var lead = s.match(/^\s*/)[0], trail = s.match(/\s*$/)[0], out = /\n/.test(t) ? c : t, ks = keys();
    for (var i = 0; i < ks.length; i++) {
      if (out.indexOf(ks[i]) >= 0) out = out.split(ks[i]).join(D[ks[i]]);
    }
    return out === (/\n/.test(t) ? c : t) ? s : lead + out + trail;
  }
  var SKIP = { SCRIPT: 1, STYLE: 1, TEXTAREA: 1, CODE: 1, PRE: 1 };
  function skip(el) {
    for (; el && el !== document.body; el = el.parentElement) {
      if (SKIP[el.tagName] || (el.classList && el.classList.contains('notr'))) return true;
    }
    return false;
  }
  var ATTRS = ['title', 'placeholder', 'aria-label', 'alt'];
  function walk(root) {
    if (root.nodeType === 3) { if (!skip(root.parentElement)) { var v = tr(root.nodeValue); if (v !== root.nodeValue) root.nodeValue = v; } return; }
    if (root.nodeType !== 1) return;
    if ((root.tagName === 'TEXTAREA' || root.tagName === 'INPUT') && !skip(root.parentElement)) {
      var ph = root.getAttribute('placeholder'), ti = root.getAttribute('title');
      if (ph && tr(ph) !== ph) root.setAttribute('placeholder', tr(ph));
      if (ti && tr(ti) !== ti) root.setAttribute('title', tr(ti));
    }
    if (skip(root)) return;
    var de = root.getAttribute && root.getAttribute('data-es');  // ambiguous texts: their Spanish wording
    if (de) { if (root.textContent !== de) root.textContent = de; return; }
    for (var a = 0; a < ATTRS.length; a++) {
      var at = root.getAttribute && root.getAttribute(ATTRS[a]);
      if (at) { var tv = tr(at); if (tv !== at) root.setAttribute(ATTRS[a], tv); }
    }
    if (root.tagName === 'INPUT' && (root.type === 'button' || root.type === 'submit') && root.value) root.value = tr(root.value);
    for (var c = root.firstChild; c; c = c.nextSibling) walk(c);
  }
  var _alert = window.alert, _confirm = window.confirm, _prompt = window.prompt;
  window.alert = function (m) { return _alert.call(window, tr(String(m))); };
  window.confirm = function (m) { return _confirm.call(window, tr(String(m))); };
  window.prompt = function (m, d) { return _prompt.call(window, tr(String(m)), d); };
  function start() {
    document.title = tr(document.title);
    walk(document.body);
    new MutationObserver(function (ms) {
      ms.forEach(function (m) {
        if (m.type === 'characterData') walk(m.target);
        else if (m.type === 'attributes') walk(m.target);
        else m.addedNodes.forEach(walk);
      });
    }).observe(document.body, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ATTRS });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();

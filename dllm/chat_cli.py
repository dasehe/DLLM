# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""`dllm chat`: chat with the loaded models from a terminal (also over SSH), without the web panel.

  dllm chat                      interactive chat with the orchestrator of this computer
  dllm chat "question"           one answer and exit
  echo "question" | dllm chat    the same, from a pipe
  dllm chat logout               forget the saved sign-in
dllm chat model                choose the model (the first time, or when several are loaded, it asks and remembers)
dllm chat --url http://192.168.1.10:8080 --api-key KEY      another orchestrator
You sign in with your DLLM user and password (asked once; the session is kept until it expires): the user needs the `chat`
permission. Over SSH: `ssh -t user@orchestrator dllm chat` (`-t` so it can ask). Without a terminal use --api-key or the
environment variables DLLM_USER and DLLM_PASSWORD.
Inside the chat: /help /models /model NAME /system TEXT /new /save FILE /quit. Ctrl-C stops an answer; Ctrl-D leaves."""
import http.client
import json
import os
import ssl
import sys
import time
import urllib.parse

DIM, RST = "\033[2m", "\033[0m"


def resolve(a):
    """(scheme, host, port, key, context) from the arguments, the environment and this computer's configuration."""
    from . import config
    cfg = config.load() or {}
    o = cfg.get("orchestrator") or {}
    url = a.url
    if not url:
        url = f"{'https' if o.get('tls') else 'http'}://127.0.0.1:{o.get('port') or 8080}"
    u = urllib.parse.urlparse(url)
    host = u.hostname or "127.0.0.1"
    scheme = u.scheme or "http"
    port = u.port or (443 if scheme == "https" else 80)
    local = host in ("127.0.0.1", "localhost", "::1")
    key = a.api_key or os.environ.get("DLLM_API_KEY")   # without a key you sign in with your DLLM user (see `signin`)
    ctx = None
    if scheme == "https":
        ctx = ssl.create_default_context()
        if local or a.insecure:   # the orchestrator's own certificate is self-signed
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
    return scheme, host, port, key, ctx


class Client:
    def __init__(self, scheme, host, port, key, ctx):
        self.scheme, self.host, self.port, self.key, self.ctx = scheme, host, port, key, ctx
        self.cookie = None

    def conn(self, timeout=600):
        if self.scheme == "https":
            return http.client.HTTPSConnection(self.host, self.port, timeout=timeout, context=self.ctx)
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

    def headers(self):
        h = {"Content-Type": "application/json"}
        if self.key:
            h["Authorization"] = "Bearer " + self.key
        elif self.cookie:
            h["Cookie"] = "dllm_session=" + self.cookie
        return h

    def models(self):
        c = self.conn(15)
        try:
            c.request("GET", "/v1/models", headers=self.headers())
            r = c.getresponse()
            raw = r.read()
        finally:
            c.close()
        if r.status in (401, 403):
            raise RuntimeError("the orchestrator asks for an API key: use --api-key or DLLM_API_KEY")
        if r.status != 200:
            raise RuntimeError(f"HTTP {r.status}: {raw[:200].decode('utf-8', 'replace')}")
        return [m["id"] for m in json.loads(raw).get("data", [])]

    def stream(self, model, messages, on_text, on_reason=None, params=None):
        """Streams one answer. Returns (text, timings/usage dict). KeyboardInterrupt closes the connection."""
        body = {"messages": messages, "stream": True, "stream_options": {"include_usage": True}}
        if model:
            body["model"] = model
        body.update(params or {})
        c = self.conn()
        try:
            c.request("POST", "/v1/chat/completions", body=json.dumps(body), headers=self.headers())
            r = c.getresponse()
            if r.status != 200:
                raise RuntimeError(f"HTTP {r.status}: {r.read()[:300].decode('utf-8', 'replace')}")
            acc, tim, usage, buf = "", None, None, b""
            while True:
                chunk = r.read1(4096) if hasattr(r, "read1") else r.read(1)
                if not chunk:
                    break
                buf += chunk
                while b"\n\n" in buf:
                    part, buf = buf.split(b"\n\n", 1)
                    line = part.decode("utf-8", "replace").strip()
                    if not line.startswith("data:") or "[DONE]" in line:
                        continue
                    try:
                        j = json.loads(line[5:])
                    except ValueError:
                        continue
                    tim = j.get("timings") or tim
                    usage = j.get("usage") or usage
                    d = ((j.get("choices") or [{}])[0]).get("delta") or {}
                    rc = d.get("reasoning_content") or d.get("reasoning")
                    if rc and on_reason:
                        on_reason(rc)
                    if d.get("content"):
                        acc += d["content"]
                        on_text(d["content"])
            return acc, {"timings": tim, "usage": usage}
        finally:
            c.close()


def stats_line(info, dur, model="", ttft=None, rchunks=0):
    """Like the panel's chat: model · tok/s · first token · prompt · response · reasoning · seconds."""
    t, u = info.get("timings") or {}, info.get("usage") or {}
    out = t.get("predicted_n") if t.get("predicted_n") is not None else u.get("completion_tokens")
    inp = t.get("prompt_n") if t.get("prompt_n") is not None else u.get("prompt_tokens")
    tps, pps = t.get("predicted_per_second"), t.get("prompt_per_second")
    parts = [model.split("/")[-1] if model else None, f"{tps:.1f} tok/s" if tps else None,
             f"1st token {ttft:.2f} s" if ttft is not None else None,
             f"prompt {inp} tok" + (f" ({pps:.0f} tok/s)" if pps else "") if inp is not None else None,
             f"response {out} tok" if out is not None else None, f"reasoning ≈ {rchunks} tok" if rchunks else None, f"{dur:.1f} s"]
    return " · ".join(x for x in parts if x)


# ------------------------------------------------------------------ attachments and per-chat parameters
TEXT_EXT = {".txt", ".md", ".json", ".csv", ".tsv", ".log", ".yaml", ".yml", ".xml", ".html", ".htm", ".py", ".js", ".ts", ".c", ".h",
            ".cpp", ".java", ".go", ".rs", ".sh", ".sql", ".ini", ".toml", ".cfg", ".conf", ".css", ".rb", ".php", ".tex"}
IMAGE_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
AUDIO_EXT = {".wav": "wav", ".mp3": "mp3"}
MAX_TEXT, MAX_MEDIA = 300 << 10, 8 << 20


def read_attachment(path):
    """("text", name, str) for a text file; ("part", name, dict) for an image or audio (OpenAI content part). ValueError if not usable."""
    import base64
    p = os.path.expanduser(path)
    if not os.path.isfile(p):
        raise ValueError(f"{path}: no such file")
    ext = os.path.splitext(p)[1].lower()
    name, size = os.path.basename(p), os.path.getsize(p)
    if ext in IMAGE_EXT or ext in AUDIO_EXT:
        if size > MAX_MEDIA:
            raise ValueError(f"{name}: too large (maximum {MAX_MEDIA >> 20} MiB)")
        b = base64.b64encode(open(p, "rb").read()).decode()
        if ext in IMAGE_EXT:
            return "part", name, {"type": "image_url", "image_url": {"url": f"data:{IMAGE_EXT[ext]};base64,{b}"}}
        return "part", name, {"type": "input_audio", "input_audio": {"data": b, "format": AUDIO_EXT[ext]}}
    if ext in TEXT_EXT or ext == "":
        if size > MAX_TEXT:
            raise ValueError(f"{name}: too large for a text file (maximum {MAX_TEXT >> 10} KiB)")
        return "text", name, open(p, "r", encoding="utf-8", errors="replace").read()
    raise ValueError(f"{name}: unsupported type (text, image png/jpg/gif/webp or audio wav/mp3)")


def user_content(text, files):
    """Content of a user message with attachments: a string when only text files, otherwise a list of parts."""
    atts = [read_attachment(f) for f in files]
    body = text + "".join(f"\n\n--- {n} ---\n{t}" for k, n, t in atts if k == "text")
    parts = [x for k, n, x in atts if k == "part"]
    return body if not parts else [{"type": "text", "text": body or "Describe this."}] + parts


def trim(msgs, keep):
    """The last `keep` messages (0 = all), never starting with an answer; the system prompt is always kept."""
    if not keep:
        return msgs
    sysm = [m for m in msgs[:1] if m.get("role") == "system"]
    rest = msgs[len(sysm):][-int(keep):]
    while rest and rest[0].get("role") != "user":
        rest = rest[1:]
    return sysm + rest


PARAMS = {"temperature": float, "top_p": float, "max_tokens": int, "seed": int}


class Status:
    """A line that shows what the model is doing while nothing is being written yet (waiting, thinking, loading...), with the seconds
    that have passed. Only on a terminal; it is erased as soon as the answer (or the reasoning, if shown) starts."""
    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, on):
        import threading
        self.on, self.text, self.t0, self.stop_ev, self.th = on, "processing your message", time.time(), threading.Event(), None
        self.lock = threading.Lock()
        self.shown = False

    def start(self):
        if not self.on:
            return
        import threading
        self.th = threading.Thread(target=self._run, daemon=True)
        self.th.start()

    def set(self, text):
        self.text = text

    def _run(self):
        i = 0
        while not self.stop_ev.wait(0.1):
            with self.lock:
                if self.stop_ev.is_set():
                    break
                sys.stdout.write(f"\r\033[K{DIM}{self.FRAMES[i % len(self.FRAMES)]} {self.text} · {time.time() - self.t0:.0f} s{RST}")
                sys.stdout.flush()
                self.shown = True
            i += 1

    def stop(self):
        if not self.on or self.stop_ev.is_set():
            return
        self.stop_ev.set()
        if self.th:
            self.th.join(1)
        with self.lock:
            if self.shown:
                sys.stdout.write("\r\033[K")
                sys.stdout.flush()


def ask(cl, model, messages, show_reasoning, tty, params=None):
    """One turn: prints the answer as it arrives. Returns the answer text or None (interrupted / error)."""
    t0 = time.time()
    state = {"reasoning": False, "rc": 0, "tfirst": None}
    st = Status(tty)

    def on_text(s):
        st.stop()
        if state["tfirst"] is None:
            state["tfirst"] = time.time() - t0
        if state["reasoning"]:
            sys.stdout.write(RST + "\n\n")
            state["reasoning"] = False
        sys.stdout.write(s)
        sys.stdout.flush()

    def on_reason(s):
        if s.lstrip().startswith("⏳"):        # the orchestrator says why it is waiting (queue, loading the model...)
            st.set(s.strip().lstrip("⏳").strip()[:100] or "waiting")
            return
        state["rc"] += 1
        if not show_reasoning:
            st.set(f"thinking… ({state['rc']} chunks of reasoning)")
            return
        st.stop()
        if not state["reasoning"]:
            sys.stdout.write((DIM + "💭 Reasoning\n") if tty else "")
            state["reasoning"] = True
        sys.stdout.write(s)
        sys.stdout.flush()
    st.start()
    try:
        text, info = cl.stream(model, messages, on_text, on_reason, params)
    except KeyboardInterrupt:
        st.stop()
        sys.stdout.write(RST + "\n[stopped]\n")
        return None
    except (RuntimeError, OSError) as e:
        st.stop()
        sys.stdout.write(RST + f"\nerror: {e}\n")
        return None
    st.stop()
    sys.stdout.write(RST + "\n")
    if tty:
        sys.stdout.write(f"{DIM}{stats_line(info, time.time() - t0, model, state["tfirst"], state["rc"])}{RST}\n")
    sys.stdout.flush()
    return text


# ------------------------------------------------------------------ sign in with a DLLM user
def _session_file():
    from . import config
    return config.home() / "chat_session.json"


def _sessions():
    try:
        d = json.loads(_session_file().read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_session(cl, user, token):
    d = _sessions()
    if token:
        d[_pref_key(cl)] = {"user": user, "token": token}
    else:
        d.pop(_pref_key(cl), None)
    try:
        f = _session_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(f), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(d, fh)
    except OSError:
        pass


def whoami(cl):
    """(user, perms) of the current credentials, or None."""
    try:
        c = cl.conn(15)
        try:
            c.request("GET", "/api/me", headers=cl.headers())
            r = c.getresponse()
            raw = r.read()
        finally:
            c.close()
        if r.status == 200:
            d = json.loads(raw)
            return d.get("user"), set(d.get("perms") or [])
    except (OSError, ValueError):
        pass
    return None


def login(cl, user, password):
    c = cl.conn(30)
    try:
        c.request("POST", "/api/login", body=json.dumps({"user": user, "password": password, "client": "terminal"}), headers={"Content-Type": "application/json"})
        r = c.getresponse()
        raw = r.read()
        cookie = r.getheader("Set-Cookie") or ""
    finally:
        c.close()
    if r.status == 429:
        raise RuntimeError(json.loads(raw).get("error", "too many failed attempts"))
    if r.status == 403:
        try:
            msg = json.loads(raw).get("error")
        except ValueError:
            msg = None
        sys.exit(msg or "this user is not allowed to chat from a terminal")
    if r.status != 200:
        raise RuntimeError("wrong user or password")
    tok = next((p.split("=", 1)[1] for p in cookie.split(";") if p.strip().startswith("dllm_session=")), None)
    if not tok:
        raise RuntimeError("the orchestrator did not open a session")
    return tok


def signin(cl, a, tty_in):
    """Credentials for this run: an API key, the saved session, no login needed, or the DLLM user and password asked here."""
    import getpass
    if cl.key:
        me = whoami(cl)
        if not me:
            sys.exit("the API key was not accepted")
    else:
        saved = _sessions().get(_pref_key(cl)) or {}
        me = None
        asked = getattr(a, "user", None) or os.environ.get("DLLM_USER")
        if saved.get("token") and not asked:        # a user (and password) given explicitly are always checked: no saved session is reused
            cl.cookie = saved["token"]
            me = whoami(cl)
            if not me:
                cl.cookie = None
        if not me:
            me = whoami(cl)                    # an orchestrator that needs no login (local no-login mode)
        if not me:
            user = getattr(a, "user", None) or os.environ.get("DLLM_USER")
            pw = os.environ.get("DLLM_PASSWORD")
            if not user and tty_in:
                last = saved.get("user")
                try:
                    while not user:
                        user = input("DLLM user" + (f" [{last}]" if last else "") + ": ").strip() or last
                except (EOFError, KeyboardInterrupt):
                    print()
                    sys.exit(1)
            if not user:
                sys.exit("sign in is needed: use `ssh -t` so it can ask for your DLLM user and password, or set DLLM_USER and "
                         "DLLM_PASSWORD, or use --api-key")
            for attempt in range(3):
                if pw is None or attempt:
                    try:
                        pw = getpass.getpass(f"Password of {user}: ")
                    except (EOFError, KeyboardInterrupt):
                        print()
                        sys.exit(1)
                try:
                    cl.cookie = login(cl, user, pw)
                    break
                except RuntimeError as e:
                    note(str(e))
                    pw = None
                    if not tty_in:
                        sys.exit(1)
            else:
                sys.exit("too many wrong attempts")
            me = whoami(cl)
            if not me:
                sys.exit("could not sign in")
            _save_session(cl, me[0], cl.cookie)
    if "chat" not in me[1]:
        sys.exit(f"the DLLM user {me[0]!r} is not allowed to chat: ask an administrator for a role with the chat permission")
    if "terminal" not in me[1] and not cl.key:
        _save_session(cl, None, None)
        sys.exit(f"the DLLM user {me[0]!r} is not allowed to chat from a terminal: ask an administrator to add the “terminal” permission "
                 "to one of its roles (Manage → Users → Roles)")
    return me[0]


# ------------------------------------------------------------------ remembered model
def _pref_file():
    from . import config
    return config.home() / "chat.json"


def _pref_key(cl):
    return f"{cl.scheme}://{cl.host}:{cl.port}"


def load_pref(cl):
    try:
        return json.loads(_pref_file().read_text()).get(_pref_key(cl))
    except (OSError, ValueError, AttributeError):
        return None


def save_pref(cl, model):
    try:
        f = _pref_file()
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            d = {}
        d[_pref_key(cl)] = model
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(d))
    except OSError:
        pass


def note(msg):
    sys.stderr.write(msg + "\n")


def choose(title, options, tty_in):
    """Numbered menu on the terminal. Returns the chosen option or None (no terminal / nothing chosen)."""
    if not tty_in:
        return None
    print(title)
    for i, o in enumerate(options, 1):
        print(f"  {i}) {o}")
    while True:
        try:
            v = input(f"Choose 1-{len(options)} (Enter to cancel): ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if not v:
            return None
        if v.isdigit() and 1 <= int(v) <= len(options):
            return options[int(v) - 1]
        print("not valid")


def api_json(cl, method, path, body=None, timeout=30):
    c = cl.conn(timeout)
    try:
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=cl.headers())
        r = c.getresponse()
        raw = r.read()
    finally:
        c.close()
    if r.status >= 400:
        try:
            msg = json.loads(raw).get("error") or raw[:200].decode("utf-8", "replace")
        except ValueError:
            msg = raw[:200].decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {r.status}: {msg}")
    return json.loads(raw or b"{}")


def load_one(cl, tty_in):
    """Nothing is loaded: offers the installed models and loads the one chosen (waits until it is ready). Returns its name or None."""
    try:
        inst = [m["name"] for m in api_json(cl, "GET", "/api/models") if isinstance(m, dict) and m.get("name")]
    except (RuntimeError, OSError, TypeError):
        inst = []
    if not inst:
        note("no model is loaded and none is installed: add one in the panel (Manage → Models → Model library)")
        return None
    pick = choose("No model is loaded. Installed models:", inst, tty_in)
    if not pick:
        note("no model is loaded. Load one with `dllm load NAME` or in the panel. Installed: " + ", ".join(inst))
        return None
    api_json(cl, "POST", "/api/load", {"model": pick, "slot": 0, "pinned": True})
    t0, last = time.time(), ""
    while time.time() - t0 < 1800:
        time.sleep(2)
        try:
            st = api_json(cl, "GET", "/api/state")
        except (RuntimeError, OSError):
            continue
        sl = [s for s in st.get("slots") or [] if s.get("model") == pick] or [st]
        state, err = sl[0].get("state"), sl[0].get("error")
        if state == "READY":
            print(f"\r{pick} is ready ({time.time() - t0:.0f} s)      ")
            return pick
        if state == "ERROR":
            note(f"it could not be loaded: {err}")
            return None
        msg = f"loading {pick}… {time.time() - t0:.0f} s"
        if msg != last:
            sys.stdout.write("\r" + msg)
            sys.stdout.flush()
            last = msg
    return None


def pick_model(cl, requested, ms, tty_in, force_choose=False):
    """Which model to talk to: --model, else the remembered one, else the only one loaded, else (first time) the user chooses
    and it is remembered. With none loaded it offers to load an installed one."""
    if requested:
        if requested not in ms:
            sys.exit(f"model {requested!r} is not loaded. Loaded: {', '.join(ms) or 'none'}")
        save_pref(cl, requested)
        return requested
    if not ms:
        m = load_one(cl, tty_in)
        if not m:
            sys.exit(1)
        save_pref(cl, m)
        return m
    pref = load_pref(cl)
    if not force_choose and pref in ms:
        return pref
    if len(ms) == 1:
        save_pref(cl, ms[0])
        return ms[0]
    m = choose("Several models are loaded. Which one do you want to use? (it is remembered; change it with `dllm chat model`)", ms, tty_in)
    if not m:
        m = ms[0]
        note(f"using {m} (several are loaded; choose with `dllm chat model`, over SSH with `ssh -t`)")
    save_pref(cl, m)
    return m


HELP = """/models          list the loaded models
/model NAME      talk to another model
/system TEXT     set the system prompt (starts a new conversation)
/file PATH       attach a text, image or audio file to your next message
/set NAME VALUE  temperature, top_p, max_tokens, seed, keep (last N messages sent), system
/params          show this chat's settings
/think on|off    show or hide the model's reasoning (shown by default)
/new             start a new conversation
/save FILE       save the conversation as text
/quit            leave (Ctrl-D too); Ctrl-C stops an answer"""


def run(a):
    scheme, host, port, key, ctx = resolve(a)
    cl = Client(scheme, host, port, key, ctx)
    words = list(getattr(a, "prompt", None) or [])
    tty_in = sys.stdin.isatty()
    if words == ["logout"]:
        saved = _sessions().get(_pref_key(cl)) or {}
        if saved.get("token"):
            cl.cookie = saved["token"]
            try:
                api_json(cl, "POST", "/api/logout", {})
            except (RuntimeError, OSError):
                pass
        _save_session(cl, None, None)
        print("signed out")
        return 0
    try:
        who = signin(cl, a, tty_in)
        ms = cl.models()
    except (RuntimeError, OSError) as e:
        sys.exit(f"could not reach DLLM at {scheme}://{host}:{port}: {e}")
    if words and words[0] == "model" and len(words) <= 2:     # `dllm chat model [NAME]`: choose (and remember) the model
        if len(words) == 2:
            a.model = words[1]
        m = pick_model(cl, a.model, ms, tty_in, force_choose=True)
        print(f"model: {m}")
        return 0
    model = pick_model(cl, a.model, ms, tty_in)
    system = a.system
    params = {k: v for k, v in (("temperature", getattr(a, "temperature", None)), ("top_p", getattr(a, "top_p", None)),
                                ("max_tokens", getattr(a, "max_tokens", None))) if v is not None}
    keep = 0
    pending = list(getattr(a, "file", None) or [])
    out_tty = sys.stdout.isatty()
    # like the panel: the reasoning is shown while the model thinks (only on a terminal: piped output stays just the answer)
    show = not getattr(a, "no_reasoning", False) and out_tty
    prompt = " ".join(words).strip()
    if not prompt and not sys.stdin.isatty():
        prompt = sys.stdin.read().strip()
    msgs = [{"role": "system", "content": system}] if system else []
    if prompt:       # one answer and exit
        try:
            msgs.append({"role": "user", "content": user_content(prompt, pending)})
        except ValueError as e:
            sys.exit(str(e))
        return 0 if ask(cl, model, msgs, show, out_tty, params) is not None else 1
    try:
        import readline  # noqa: F401  (line editing and history)
    except ImportError:
        pass
    print(f"DLLM chat · {model} · {who} @ {scheme}://{host}:{port}   (/help for commands, Ctrl-D to leave)")
    while True:
        try:
            line = input("› ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not line:
            continue
        if line.startswith("/"):
            cmd, _, arg = line.partition(" ")
            arg = arg.strip()
            if cmd in ("/quit", "/exit", "/q"):
                return 0
            if cmd == "/help":
                print(HELP)
            elif cmd == "/models":
                try:
                    ms = cl.models()
                except (RuntimeError, OSError) as e:
                    print(f"error: {e}")
                    continue
                print("\n".join(("* " if m == model else "  ") + m for m in ms))
            elif cmd == "/model":
                if arg in ms:
                    model = arg
                    save_pref(cl, model)
                    print(f"now talking to {model}")
                else:
                    print("not loaded. /models lists them")
            elif cmd == "/file":
                if not arg:
                    print("usage: /file PATH  (text, image or audio; sent with your next message)")
                    continue
                try:
                    k, n, _ = read_attachment(arg)
                except ValueError as e:
                    print(f"error: {e}")
                    continue
                pending.append(arg)
                print(f"attached {n} ({k}); it goes with your next message ({len(pending)} pending)")
            elif cmd == "/set":
                name, _, val = arg.partition(" ")
                name, val = name.lower(), val.strip()
                try:
                    if name in PARAMS:
                        if val in ("", "default", "none"):
                            params.pop(name, None)
                        else:
                            params[name] = PARAMS[name](val)
                    elif name == "keep":
                        keep = int(val or 0)
                    elif name == "system":
                        system = val or None
                        msgs = [{"role": "system", "content": system}] if system else []
                        print("system prompt set; new conversation")
                        continue
                    else:
                        print("usage: /set temperature|top_p|max_tokens|seed|keep|system VALUE  (empty or `default` clears it)")
                        continue
                except ValueError:
                    print("not a valid value")
                    continue
                print("ok")
            elif cmd == "/params":
                print(f"model: {model}\nsystem: {system or '(the model default)'}\n" + "\n".join(f"{k}: {v}" for k, v in params.items())
                      + f"\nkeep: {keep or 'all messages'}\nfiles pending: {len(pending)}")
            elif cmd == "/think":
                show = arg.lower() not in ("off", "no", "0", "hide")
                print("reasoning " + ("shown" if show else "hidden"))
            elif cmd == "/new":
                msgs = [{"role": "system", "content": system}] if system else []
                print("new conversation")
            elif cmd == "/system":
                system = arg or None
                msgs = [{"role": "system", "content": system}] if system else []
                print("system prompt set; new conversation")
            elif cmd == "/save":
                if not arg:
                    print("usage: /save FILE")
                    continue
                try:
                    with open(arg, "w", encoding="utf-8") as f:
                        for m in msgs:
                            f.write(f"{m['role']}: {m['content']}\n\n")
                    print(f"saved to {arg}")
                except OSError as e:
                    print(f"error: {e}")
            else:
                print("unknown command; /help")
            continue
        try:
            msgs.append({"role": "user", "content": user_content(line, pending)})
        except ValueError as e:
            print(f"error: {e}")
            continue
        if pending:
            print(f"(sent with {len(pending)} file(s))")
        pending = []
        text = ask(cl, model, trim(msgs, keep), show, True, params)
        if text is None:
            msgs.pop()
        else:
            msgs.append({"role": "assistant", "content": text})

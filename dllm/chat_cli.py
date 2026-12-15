# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""`dllm chat`: chat with the loaded models from a terminal (also over SSH), without the web panel.

  dllm chat                      interactive chat with the orchestrator of this computer
  dllm chat "question"           one answer and exit
  echo "question" | dllm chat    the same, from a pipe
  dllm chat --url http://192.168.1.10:8080 --api-key KEY      another orchestrator
Over SSH: `ssh user@orchestrator dllm chat` (add `-t` if the terminal looks odd).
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
    from . import config, users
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
    key = a.api_key or os.environ.get("DLLM_API_KEY")
    if not key and local:
        try:
            key = users.read_local_token()
        except Exception:   # noqa: BLE001
            key = None
    if not key:
        key = o.get("api_key") or None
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

    def conn(self, timeout=600):
        if self.scheme == "https":
            return http.client.HTTPSConnection(self.host, self.port, timeout=timeout, context=self.ctx)
        return http.client.HTTPConnection(self.host, self.port, timeout=timeout)

    def headers(self):
        h = {"Content-Type": "application/json"}
        if self.key:
            h["Authorization"] = "Bearer " + self.key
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

    def stream(self, model, messages, on_text, on_reason=None):
        """Streams one answer. Returns (text, timings/usage dict). KeyboardInterrupt closes the connection."""
        body = {"messages": messages, "stream": True, "stream_options": {"include_usage": True}}
        if model:
            body["model"] = model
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


def stats_line(info, dur):
    t, u = info.get("timings") or {}, info.get("usage") or {}
    out = t.get("predicted_n") or u.get("completion_tokens")
    tps = t.get("predicted_per_second")
    parts = []
    if tps:
        parts.append(f"{tps:.1f} tok/s")
    if out:
        parts.append(f"{out} tokens")
    parts.append(f"{dur:.1f} s")
    return " · ".join(parts)


def ask(cl, model, messages, show_reasoning, tty):
    """One turn: prints the answer as it arrives. Returns the answer text or None (interrupted / error)."""
    t0 = time.time()
    state = {"reasoning": False}

    def on_text(s):
        if state["reasoning"]:
            sys.stdout.write(RST + "\n")
            state["reasoning"] = False
        sys.stdout.write(s)
        sys.stdout.flush()

    def on_reason(s):
        if not show_reasoning:
            return
        if not state["reasoning"]:
            sys.stdout.write(DIM if tty else "")
            state["reasoning"] = True
        sys.stdout.write(s)
        sys.stdout.flush()
    try:
        text, info = cl.stream(model, messages, on_text, on_reason)
    except KeyboardInterrupt:
        sys.stdout.write(RST + "\n[stopped]\n")
        return None
    except (RuntimeError, OSError) as e:
        sys.stdout.write(RST + f"\nerror: {e}\n")
        return None
    sys.stdout.write(RST + "\n")
    if tty:
        sys.stdout.write(f"{DIM}{stats_line(info, time.time() - t0)}{RST}\n")
    sys.stdout.flush()
    return text


HELP = """/models          list the loaded models
/model NAME      talk to another model
/system TEXT     set the system prompt (starts a new conversation)
/new             start a new conversation
/save FILE       save the conversation as text
/quit            leave (Ctrl-D too); Ctrl-C stops an answer"""


def run(a):
    scheme, host, port, key, ctx = resolve(a)
    cl = Client(scheme, host, port, key, ctx)
    try:
        ms = cl.models()
    except (RuntimeError, OSError) as e:
        sys.exit(f"could not reach DLLM at {scheme}://{host}:{port}: {e}")
    if not ms:
        sys.exit("no model is loaded: load one in the panel (Manage → Models) or with `dllm load`")
    model = a.model or ms[0]
    if a.model and a.model not in ms:
        sys.exit(f"model {a.model!r} is not loaded. Loaded: {', '.join(ms)}")
    system = a.system
    prompt = " ".join(a.prompt).strip() if getattr(a, "prompt", None) else ""
    if not prompt and not sys.stdin.isatty():
        prompt = sys.stdin.read().strip()
    msgs = [{"role": "system", "content": system}] if system else []
    if prompt:       # one answer and exit
        msgs.append({"role": "user", "content": prompt})
        return 0 if ask(cl, model, msgs, a.reasoning, False) is not None else 1
    try:
        import readline  # noqa: F401  (line editing and history)
    except ImportError:
        pass
    print(f"DLLM chat · {model} · {scheme}://{host}:{port}   (/help for commands, Ctrl-D to leave)")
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
                    print(f"now talking to {model}")
                else:
                    print("not loaded. /models lists them")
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
        msgs.append({"role": "user", "content": line})
        text = ask(cl, model, msgs, a.reasoning, True)
        if text is None:
            msgs.pop()
        else:
            msgs.append({"role": "assistant", "content": text})

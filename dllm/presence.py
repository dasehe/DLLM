# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Know whether the panel (or the wizard) is still open in some browser and hide/show the console.

- Each panel tab pings every few seconds (`/api/ui/ping?id=...`) and when it closes (`/api/ui/bye`, with
    sendBeacon). With no pings for PRESENCE_TIMEOUT it is considered closed (browsers slow down timers in
    background tabs, hence the wide margin).
- `watch()` is used by `dllm open` and the wizard: with the console hidden, if the browser is closed and the program
    keeps running, the console reappears with a menu to open it again.
"""
import ctypes
import os
import re
import threading
import time

PRESENCE_TIMEOUT = 150.0  # s without pings from a tab -> closed
BYE_GRACE = 6.0           # s after the last tab closes before asking (reload = bye + ping)
RE_ID = re.compile(r"^[\w-]{4,64}$")


class Presence:
    def __init__(self, timeout=PRESENCE_TIMEOUT):
        self.timeout = timeout
        self.clients = {}
        self.seen = False
        self.lock = threading.Lock()

    def touch(self, cid):
        if cid and RE_ID.match(cid):
            with self.lock:
                self.clients[cid] = time.time()
                self.seen = True

    def bye(self, cid):
        with self.lock:
            self.clients.pop(cid, None)

    def view(self):
        now = time.time()
        with self.lock:
            for k in [k for k, t in self.clients.items() if now - t > self.timeout]:
                del self.clients[k]
            return {"active": len(self.clients), "seen": self.seen}


# ------------------------------------------------------------------ console (Windows)
def _console():
    if os.name != "nt":
        return None
    try:
        return ctypes.windll.kernel32.GetConsoleWindow() or None
    except Exception:
        return None


def hide_console():
    """Hides the program's own console window (Windows). Returns True if there was one to hide."""
    h = _console()
    if h:
        ctypes.windll.user32.ShowWindow(h, 0)  # SW_HIDE
    return bool(h)


def show_console():
    h = _console()
    if not h:
        return
    u = ctypes.windll.user32
    u.ShowWindow(h, 9)  # SW_RESTORE
    try:  # Windows only lets a window come to the front after a keypress: Alt is simulated
        u.keybd_event(0x12, 0, 0, 0)
        u.keybd_event(0x12, 0, 2, 0)
    except Exception:
        pass
    u.SetForegroundWindow(h)


def watch(get_view, reopen, what="the panel", stop=None, poll=2.0, ask=input, out=print, running="DLLM"):
    """Watches the open tabs. When the last one closes (and the program is still alive), shows the console and
    asks. get_view() -> {"active", "seen"} or None if the program no longer responds. reopen() opens the browser.
    stop() (optional) stops the program. Returns the exit reason: "quit", "stopped" or "finished"."""
    idle_since = None
    while True:
        v = get_view()
        if v is None:
            return "finished"
        if v["active"]:
            idle_since = None
        elif v["seen"]:
            idle_since = idle_since or time.time()
            if time.time() - idle_since >= BYE_GRACE:
                show_console()
                out(f"\nYou closed {what}, but {running} is still running.")
                opts = "[A] Open again" + ("   [P] Stop DLLM" if stop else "") + "   [Enter] Quit"
                out(opts + (f"  ({running} will keep working)" if stop else ""))
                try:
                    c = ask("> ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    c = ""
                if c in ("a", "open"):
                    reopen()
                    hide_console()
                    idle_since = None
                    time.sleep(max(poll, BYE_GRACE))  # time for the new tab to ping
                    continue
                if c in ("p", "stop") and stop:
                    stop()
                    return "stopped"
                return "quit"
        time.sleep(poll)

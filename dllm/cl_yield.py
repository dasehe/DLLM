# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 dasehe and DLLM contributors
"""A computer somebody is using (a game, another program on the GPU): DLLM counts the memory those programs take and,
where the node says so, leaves that computer to them until they finish."""
from .orch_base import *  # noqa: F401,F403

GiB = 1 << 30


class YieldMixin:
    BUSY_BYTES = 2 * GiB      # GPU memory of other programs that means "somebody is using it" (a desktop takes ~0.3 GiB)
    IDLE_BYTES = 3 * GiB // 2
    BUSY_AFTER = 20.0         # s above the mark before reacting (a program that only peeks at the GPU is ignored)
    IDLE_AFTER = 90.0         # s below it before using the computer again (a game changing level, a restart)
    OTHERS_ROOM = GiB         # left free above what the other programs use now: they may ask for more
    MODES = ("share", "yield", "ignore")

    def when_used(self, n):
        """"yield": leave the computer while in use (default on Windows, where people sit at it); "share": use only the
        memory the others leave free; "ignore": as if nobody else were there."""
        v = self.node_settings(n.name).get("when_used")
        if v in self.MODES:
            return v
        return "yield" if str((n.info or {}).get("os") or "").lower().startswith("windows") else "share"

    def track_use(self):
        """Called every second by the main slot: which computers are being used by other programs."""
        state = self.__dict__.setdefault("_use", {})
        now = time.time()
        for n in self.reg.all():
            other = (n.info or {}).get("gpu_other")
            u = state.setdefault(n.id, {"busy": False, "since": None})
            if not self.reg.is_up(n) or other is None:
                if not self.reg.is_up(n):
                    u.update(busy=False, since=None)
                continue
            flip = other < self.IDLE_BYTES if u["busy"] else other > self.BUSY_BYTES
            if not flip:
                u["since"] = None
                continue
            u["since"] = u["since"] or now
            if now - u["since"] >= (self.IDLE_AFTER if u["busy"] else self.BUSY_AFTER):
                u.update(busy=not u["busy"], since=None)
                mode = self.when_used(n)
                what = ("it is left to them" if mode == "yield" else "only the free memory is used") if u["busy"] else "DLLM uses it again"
                if mode != "ignore":
                    self.event(f"{n.name}: " + (f"other programs are using the GPU ({other / GiB:.1f} GiB): " if u["busy"]
                                                else "no longer in use: ") + what, node=n.name, kind="node")

    def in_use(self, n):
        return bool((getattr(self.parent or self, "_use", {}).get(n.id) or {}).get("busy"))

    def paused(self, n):
        """Disabled in the panel by its owner, who needs the computer for something else."""
        return self.node_settings(n.name).get("enabled") is False

    def yielded(self):
        """Names of the computers DLLM is not using now: somebody else is, or they are paused."""
        return {n.name for n in self.reg.all() if self.paused(n) or (self.in_use(n) and self.when_used(n) == "yield")}

    def cap_for_others(self, n, cap):
        """VRAM DLLM may take on a node: never what other programs are using (plus some room for them)."""
        i = n.info or {}
        other, total = i.get("gpu_other"), (i.get("gpu") or {}).get("total")
        if other is None or not total or other <= self.IDLE_BYTES or self.when_used(n) == "ignore":
            return cap
        return max(0, min(cap, int(total - other - self.OTHERS_ROOM)))

    def limited_by_use(self):
        """Computers planned with less (or nothing) because somebody is using them."""
        return {n.name for n in self.reg.all() if self.paused(n) or (self.in_use(n) and self.when_used(n) != "ignore")}

    def squeezed(self):
        """Node of this slot that has to be left: its name, if it was paused, or somebody started using it and the model
        has to move (yield) or no longer fits next to the other programs (share)."""
        root = self.parent or self
        for nid in list(self.used):
            n = self.reg.get(nid)
            if n and self.paused(n):
                return n.name
            if not n or not self.in_use(n):
                continue
            mode = self.when_used(n)
            if mode == "yield":
                return n.name
            i = n.info or {}
            total, other = (i.get("gpu") or {}).get("total"), i.get("gpu_other")
            ours = sum((r.get("vram") or {}).get(nid, 0) for r in list(root.ledger.res.values()))
            if mode == "share" and total and other is not None and ours and other + ours > total - GiB // 5:
                return n.name
        return None

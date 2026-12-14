# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Self-calibration: learns from the REAL speed of the loaded models how wrong the planner's estimate is on
each node and device, and corrects it in later splits.

Each split entry (node, gpu|cpu, dense|moe) has a factor k (1 = the estimate is right; 2 = it takes twice as long).
With a real measurement T (seconds per token, generation only and with a single request in flight) and the plan's
estimate T_est = Σ t_i + fixed (t_i already multiplied by its k), the correction r = (T − fixed) / Σ t_i is spread across the entries
according to the share of the time each contributes: k_i ← k_i · r^(ALPHA · t_i / Σ t). With a single device it converges
quickly; with several, as different splits are seen, each factor approaches its own. Factors are limited to
[K_MIN, K_MAX] and saved in calibration.json (they can be viewed and reset from the panel or the API).

Two levels: the device's GENERAL factor (node|gpu|dense) serves models not yet measured, and the
MODEL's factor on that device (m:model|node|gpu) rules as soon as it exists: each model deviates in its own way
(e.g. on the same CPU one runs 15 % faster than estimated and another 15 % slower)."""
import json
import threading
import time

ALPHA = 0.4          # how much the model's factor moves with each measurement (exponential average on a logarithmic scale;
                     # the first measurements make the true average: 1, 1/2, 1/3... until reaching ALPHA)
ALPHA_GENERIC = 0.15  # the general one moves less: different models push it
K_MIN, K_MAX = 0.3, 3.0
MAX_SPLIT_S = 0.12   # maximum learned cost of splitting across machines (per remote machine and token)
MIN_TOKENS = 32      # minimum generated tokens for a measurement to count
MAX_SKEW = 4.0       # measurements more than 4x away from the estimate are discarded (probably not decoding)


def key(node, device, moe, model=None):
    dev = "cpu" if device == "cpu" else "gpu"
    return f"m:{model}|{node}|{dev}" if model else f"{node}|{dev}|{'moe' if moe else 'dense'}"


def parse(k):
    """Key -> {model, node, device, kind}."""
    if k.startswith("m:"):
        model, node, dev = k[2:].rsplit("|", 2)
        return {"model": model, "node": node, "device": dev, "kind": None}
    node, dev, kind = k.rsplit("|", 2)
    return {"model": None, "node": node, "device": dev, "kind": kind}


def contended(my_nodes, others):
    """Is another model generating RIGHT NOW on any of the same machines? `others`: [(machines, requests in flight)] of the
    other slots. Then the measured speed is that of sharing the GPU/CPU, not of the split, and it is useless for learning
    (0.47.1: with several models at once, factors of 2-3 were learned and the planner thought healthy GPUs were slower)."""
    mine = set(my_nodes or ())
    return any(inflight and mine & set(nodes or ()) for nodes, inflight in others)


def sample(prev, cur):
    """Decoding measurement between two readings of llama-server's /metrics: seconds per token or None.
    prev/cur: {"tokens": tokens_predicted_total, "seconds": tokens_predicted_seconds_total, "busy": requests}."""
    if not prev or not cur:
        return None
    if None in (prev.get("tokens"), prev.get("seconds"), cur.get("tokens"), cur.get("seconds")):
        return None
    if (prev.get("busy") or 0) > 1 or (cur.get("busy") or 0) > 1:  # several at once: not a single stream
        return None
    dt, ds = cur["tokens"] - prev["tokens"], cur["seconds"] - prev["seconds"]
    if dt < MIN_TOKENS or ds <= 0:
        return None
    return ds / dt


def window_done(anchor, cur):
    """Must a new measurement window start at `cur`? Yes if there was none, if one was already taken (enough tokens), if
    there are several simultaneous requests or if the counters do not add up (llama-server restarted)."""
    if not anchor or (cur.get("busy") or 0) > 1 or (anchor.get("busy") or 0) > 1:
        return True
    if None in (anchor.get("tokens"), cur.get("tokens"), anchor.get("seconds"), cur.get("seconds")):
        return True
    if cur["tokens"] < anchor["tokens"] or cur["seconds"] < anchor["seconds"]:
        return True
    return cur["tokens"] - anchor["tokens"] >= MIN_TOKENS


class Calibration:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.data = {}
        self.split = {}   # "model|node" (or "*|node", the general one) -> {"s": seconds per token, "n": measurements}
        try:
            d = json.loads(path.read_text())
            if isinstance(d, dict):
                self.data = {k: v for k, v in d.items() if isinstance(v, dict) and isinstance(v.get("k"), (int, float))}
                sp = d.get("_split")
                if isinstance(sp, dict):
                    self.split = {k: v for k, v in sp.items() if isinstance(v, dict) and isinstance(v.get("s"), (int, float))}
        except (OSError, ValueError):
            pass

    def factor(self, node, device, moe, model=None):
        e = (self.data.get(key(node, device, moe, model)) if model else None) or self.data.get(key(node, device, moe))
        return float(e["k"]) if e else 1.0

    def split_s(self, node, model=None):
        """Seconds per token that splitting across machines with this node costs: this model's if known, otherwise the general one."""
        e = (self.split.get(f"{model}|{node}") if model else None) or self.split.get(f"*|{node}")
        return float(e["s"]) if e else 0.0

    def _save(self):
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(dict(self.data, _split=self.split), indent=1, sort_keys=True))
            tmp.replace(self.path)
        except OSError:
            pass

    def update(self, plan, t_real, moe, model=None):
        """Adjust the factors of the plan's entries with a real measurement (s/token): the model's (if given) and the
        general one of each device. Returns the change or None."""
        parts = [(a, a.get("t_s") or 0) for a in (plan or {}).get("assignments") or [] if a.get("t_s")]
        total = sum(t for _, t in parts)
        if not parts or total <= 0 or not t_real or t_real <= 0:
            return None
        fixed = (plan.get("fixed_s") or 0)
        est = total + fixed
        if not (1 / MAX_SKEW <= t_real / est <= MAX_SKEW):
            return None
        out = {}
        now = int(time.time())
        hosts = {}
        for a in (plan or {}).get("assignments") or []:
            hosts.setdefault(a.get("host_id") or a.get("node_id"), a)
        remote = [a for a in hosts.values() if (a.get("tier") or 0) > 0]
        if len(hosts) >= 2 and remote:
            # split across machines: what is missing (or in excess) compared to the estimate belongs to the split, not to each device
            # (those factors are learned with single-machine splits) -> learned as a cost per remote machine
            share = (t_real - est) / len(remote)
            used = plan.get("split_s") or {}
            with self.lock:
                for a in remote:
                    node, cur = a.get("name"), float(used.get(a.get("name")) or 0.0)
                    target = min(MAX_SPLIT_S, max(0.0, cur + share))
                    for kk, alpha in (((f"{model}|{node}" if model else None), ALPHA), (f"*|{node}", ALPHA_GENERIC)):
                        if not kk:
                            continue
                        e = self.split.setdefault(kk, {"s": cur, "n": 0})
                        al = max(alpha, 1 / (e["n"] + 1))
                        e["s"] = round(min(MAX_SPLIT_S, max(0.0, e["s"] + al * (target - e["s"]))), 5)
                        e["n"] += 1
                        e["t"] = now
                        out["split:" + kk] = e["s"]
                self._save()
            return {"est_tok_s": round(1 / est, 2), "real_tok_s": round(1 / t_real, 2), "factors": out}

        def bump(k, start, r, alpha, w):
            e = self.data.setdefault(k, {"k": round(start, 4), "n": 0})
            a = max(alpha, 1 / (e["n"] + 1))  # a true average at the beginning (the 1st measurement counts fully), then smooth
            e["k"] = round(min(K_MAX, max(K_MIN, e["k"] * r ** min(1.0, a * w))), 4)
            e["n"] += 1
            e["t"] = now
            out[k] = e["k"]

        def weights(ts):
            # the blame is spread by each entry's share of the time (w_i), normalized with Σ w² so that the
            # TOTAL estimate moves as much as it should: with two devices half and half, each moves fully (before, only
            # half, and a split across two GPUs took twice as long to converge)
            tot = sum(ts) or 1.0
            w = [t / tot for t in ts]
            q = sum(x * x for x in w) or 1.0
            return [x / q for x in w]

        with self.lock:
            # the general one: the measurement compared with what would have been estimated with the general factors
            gen = [(a, t / (a.get("calib") or 1.0) * self.factor(a.get("name"), a.get("device"), moe)) for a, t in parts]
            rg = max(1e-3, t_real - fixed) / sum(t for _, t in gen)
            for (a, _), w in zip(gen, weights([t for _, t in gen])):
                bump(key(a.get("name"), a.get("device"), moe), 1.0, rg, ALPHA_GENERIC, w)
            if model:  # the model's: starts from the factor the plan used (the general one if it had none yet)
                r = max(1e-3, t_real - fixed) / total
                for (a, _), w in zip(parts, weights([t for _, t in parts])):
                    bump(key(a.get("name"), a.get("device"), moe, model), a.get("calib") or 1.0, r, ALPHA, w)
            self._save()
        return {"est_tok_s": round(1 / est, 2), "real_tok_s": round(1 / t_real, 2), "factors": out}

    def view(self):
        with self.lock:
            return {"entries": [dict(parse(k), key=k, k=v["k"], samples=v.get("n", 0), t=v.get("t"))
                                for k, v in sorted(self.data.items())],
                    "splits": [{"model": (k.split("|", 1)[0] if not k.startswith("*|") else None), "node": k.split("|", 1)[1],
                                "ms": round(v["s"] * 1000, 1), "samples": v.get("n", 0)} for k, v in sorted(self.split.items())]}

    def rename(self, old, new):
        """A node is renamed: what was learned for it moves to the new name (if there was already data under the new name,
        the one with more measurements is kept)."""
        with self.lock:
            moved = {}
            for k in list(self.data):
                p = parse(k)
                if p["node"] != old:
                    continue
                nk = key(new, p["device"], p["kind"] == "moe", p["model"])
                e = self.data.pop(k)
                if nk not in self.data or self.data[nk].get("n", 0) < e.get("n", 0):
                    self.data[nk] = e
                moved[k] = nk
            for k in list(self.split):   # the cost of splitting also travels with the node
                mdl, node = k.split("|", 1)
                if node == old:
                    nk = f"{mdl}|{new}"
                    e = self.split.pop(k)
                    if nk not in self.split or self.split[nk].get("n", 0) < e.get("n", 0):
                        self.split[nk] = e
                    moved[k] = nk
            if moved:
                self._save()
        return moved

    def reset(self, node=None):
        with self.lock:
            self.data = {k: v for k, v in self.data.items() if node and parse(k)["node"] != node}
            self.split = {k: v for k, v in self.split.items() if node and k.split("|", 1)[1] != node}
            self._save()
        return self.view()

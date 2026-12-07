# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Autocalibración: aprende de la velocidad REAL de los modelos cargados cuánto se equivoca la estimación del
planificador en cada nodo y dispositivo, y la corrige en los repartos siguientes.

Cada entrada del reparto (nodo, gpu|cpu, denso|moe) tiene un factor k (1 = la estimación acierta; 2 = tarda el doble).
Con una medida real T (segundos por token, solo generación y con una sola petición en curso) y la estimación del plan
T_est = Σ t_i + fijo (t_i ya multiplicado por su k), la corrección r = (T − fijo) / Σ t_i se reparte entre las entradas
según la parte del tiempo que aporta cada una: k_i ← k_i · r^(ALPHA · t_i / Σ t). Con un solo dispositivo converge
enseguida; con varios, al ir viendo repartos distintos, cada factor se acerca al suyo. Los factores se limitan a
[K_MIN, K_MAX] y se guardan en calibration.json (se pueden ver y restablecer desde el panel o la API).

Dos niveles: el factor GENERAL del dispositivo (nodo|gpu|denso) sirve para modelos que aún no se han medido, y el
factor DEL MODELO en ese dispositivo (m:modelo|nodo|gpu) manda en cuanto existe: cada modelo se desvía a su manera
(p. ej. en la misma CPU uno va un 15 % más rápido de lo estimado y otro un 15 % más lento)."""
import json
import threading
import time

ALPHA = 0.4          # cuánto se mueve el factor del modelo con cada medida (media exponencial en escala logarítmica;
                     # las primeras medidas hacen la media real: 1, 1/2, 1/3… hasta llegar a ALPHA)
ALPHA_GENERIC = 0.15  # el general se mueve menos: lo empujan modelos distintos
K_MIN, K_MAX = 0.3, 3.0
MAX_SPLIT_S = 0.12   # coste máximo aprendido de repartir entre equipos (por equipo remoto y token)
MIN_TOKENS = 32      # tokens generados mínimos para que una medida cuente
MAX_SKEW = 4.0       # medidas más de 4× lejos de la estimación se descartan (probablemente no son de decodificación)


def key(node, device, moe, model=None):
    dev = "cpu" if device == "cpu" else "gpu"
    return f"m:{model}|{node}|{dev}" if model else f"{node}|{dev}|{'moe' if moe else 'dense'}"


def parse(k):
    """Clave → {model, node, device, kind}."""
    if k.startswith("m:"):
        model, node, dev = k[2:].rsplit("|", 2)
        return {"model": model, "node": node, "device": dev, "kind": None}
    node, dev, kind = k.rsplit("|", 2)
    return {"model": None, "node": node, "device": dev, "kind": kind}


def contended(my_nodes, others):
    """¿Otro modelo está generando AHORA en alguno de los mismos equipos? `others`: [(equipos, peticiones en curso)] de los
    demás slots. Entonces la velocidad medida es la de compartir la GPU/CPU, no la del reparto, y no sirve para aprender
    (0.47.1: con varios modelos a la vez se aprendían factores de 2-3 y el planificador creía más lentas unas GPU sanas)."""
    mine = set(my_nodes or ())
    return any(inflight and mine & set(nodes or ()) for nodes, inflight in others)


def sample(prev, cur):
    """Medida de decodificación entre dos lecturas de /metrics de llama-server: segundos por token o None.
    prev/cur: {"tokens": tokens_predicted_total, "seconds": tokens_predicted_seconds_total, "busy": peticiones}."""
    if not prev or not cur:
        return None
    if None in (prev.get("tokens"), prev.get("seconds"), cur.get("tokens"), cur.get("seconds")):
        return None
    if (prev.get("busy") or 0) > 1 or (cur.get("busy") or 0) > 1:  # varias a la vez: no es un solo stream
        return None
    dt, ds = cur["tokens"] - prev["tokens"], cur["seconds"] - prev["seconds"]
    if dt < MIN_TOKENS or ds <= 0:
        return None
    return ds / dt


def window_done(anchor, cur):
    """¿Hay que empezar una ventana de medida nueva en `cur`? Sí si no había, si ya se midió (tokens suficientes), si
    hay varias peticiones a la vez o si los contadores no cuadran (llama-server reiniciado)."""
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
        self.split = {}   # «modelo|nodo» (o «*|nodo», el general) → {"s": segundos por token, "n": medidas}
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
        """Segundos por token que cuesta repartir entre equipos con este nodo: el de este modelo si lo conocemos, si no el general."""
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
        """Ajusta los factores de las entradas del plan con una medida real (s/token): el del modelo (si se indica) y el
        general de cada dispositivo. Devuelve el cambio o None."""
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
            # reparto entre equipos: lo que falta (o sobra) respecto a la estimación es del reparto, no de cada dispositivo
            # (esos factores se aprenden con repartos de un solo equipo) → se aprende como coste por equipo remoto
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
            a = max(alpha, 1 / (e["n"] + 1))  # media de verdad al principio (la 1ª medida cuenta entera), luego suave
            e["k"] = round(min(K_MAX, max(K_MIN, e["k"] * r ** min(1.0, a * w))), 4)
            e["n"] += 1
            e["t"] = now
            out[k] = e["k"]

        def weights(ts):
            # la culpa se reparte por la parte del tiempo de cada entrada (w_i), normalizada con Σ w² para que la
            # estimación TOTAL se mueva lo que toca: con dos dispositivos a medias, cada uno se mueve entero (antes la
            # mitad, y un reparto entre dos GPU tardaba el doble en converger)
            tot = sum(ts) or 1.0
            w = [t / tot for t in ts]
            q = sum(x * x for x in w) or 1.0
            return [x / q for x in w]

        with self.lock:
            # el general: la medida comparada con lo que habría estimado con los factores generales
            gen = [(a, t / (a.get("calib") or 1.0) * self.factor(a.get("name"), a.get("device"), moe)) for a, t in parts]
            rg = max(1e-3, t_real - fixed) / sum(t for _, t in gen)
            for (a, _), w in zip(gen, weights([t for _, t in gen])):
                bump(key(a.get("name"), a.get("device"), moe), 1.0, rg, ALPHA_GENERIC, w)
            if model:  # el del modelo: parte del factor con el que se planificó (el general si aún no tenía)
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
        """Un nodo cambia de nombre: lo aprendido para él pasa al nombre nuevo (si ya había datos con el nombre nuevo,
        se queda el que tenga más medidas)."""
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
            for k in list(self.split):   # el coste de repartir también viaja con el nodo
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

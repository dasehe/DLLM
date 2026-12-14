# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando y colaboradores de DLLM
"""Cola de admisión con prioridades por modelo (0.41.0).

Cada modelo cargado tiene un número de «carriles» (los huecos paralelos de llama-server: ajuste `parallel`, por defecto 4).
Una petición ocupa un carril mientras se atiende; si no hay libres, espera en una cola ordenada por prioridad (1 = la
primera; dentro de la misma, por orden de llegada). Así quien tiene prioridad adelanta a las demás peticiones en espera
y la cola deja de ser la FIFO interna de llama-server. El carril sirve además de afinidad de sesión: una conversación
vuelve al mismo carril si está libre (aprovecha la caché de contexto de ese hueco). Solo biblioteca estándar."""
import collections
import heapq
import itertools
import threading
import time

DEFAULT_PRIORITY = 5
MIN_PRIORITY, MAX_PRIORITY = 1, 9


class GateTimeout(Exception):
    """La petición esperó en la cola más de lo permitido."""

    def __init__(self, waited, ahead):
        super().__init__(f"{waited:.0f} s in the queue")
        self.waited, self.ahead = waited, ahead


class PriorityGate:
    def __init__(self, capacity=4):
        self.cv = threading.Condition()
        self.capacity = max(1, int(capacity))
        self.busy = set()            # carriles ocupados
        self.heap = []               # (prioridad, nº de llegada, ticket)
        self.seq = itertools.count()
        self.waits = collections.deque(maxlen=200)   # segundos que esperaron las últimas peticiones
        self.served = 0

    # ------------------------------------------------------------ estado
    def active(self):
        with self.cv:
            return len(self.busy)

    def queued(self):
        with self.cv:
            return len(self.heap)

    def set_capacity(self, n):
        n = max(1, int(n))
        with self.cv:
            if n != self.capacity:
                self.capacity = n
                self.cv.notify_all()

    def stats(self):
        with self.cv:
            w = sorted(self.waits)
            return {"capacity": self.capacity, "active": len(self.busy), "queued": len(self.heap), "served": self.served,
                    "wait_avg_ms": round(sum(w) / len(w) * 1000) if w else None,
                    "wait_p95_ms": round(w[min(len(w) - 1, int(len(w) * 0.95))] * 1000) if w else None}

    # ------------------------------------------------------------ uso
    def _free_lane(self, prefer):
        if prefer is not None and prefer < self.capacity and prefer not in self.busy:
            return prefer
        for i in range(self.capacity):
            if i not in self.busy:
                return i
        return None

    def acquire(self, priority=DEFAULT_PRIORITY, timeout=300.0, prefer=None, on_wait=None):
        """Espera su turno y devuelve el carril. `prefer`: carril que ocupó esta sesión (si está libre). `on_wait(
        segundos, por_delante)` se llama cada ~0.5 s mientras espera. Lanza GateTimeout si pasa `timeout` s."""
        priority = min(MAX_PRIORITY, max(MIN_PRIORITY, int(priority)))
        ticket = object()
        t0 = time.time()
        with self.cv:
            entry = (priority, next(self.seq), ticket)
            heapq.heappush(self.heap, entry)
            try:
                while True:
                    if self.heap[0][2] is ticket:       # soy la primera de la cola
                        lane = self._free_lane(prefer)
                        if lane is not None:
                            heapq.heappop(self.heap)
                            self.busy.add(lane)
                            self.waits.append(time.time() - t0)
                            self.served += 1
                            self.cv.notify_all()       # la siguiente de la cola puede tener también carril libre
                            return lane
                    left = timeout - (time.time() - t0)
                    if left <= 0:
                        ahead = sum(1 for e in self.heap if e < entry)
                        raise GateTimeout(time.time() - t0, ahead)
                    if on_wait:
                        ahead = sum(1 for e in self.heap if e < entry)
                        self.cv.release()
                        try:
                            on_wait(time.time() - t0, ahead)
                        finally:
                            self.cv.acquire()
                    self.cv.wait(min(0.5, left))
            except BaseException:
                if entry in self.heap:
                    self.heap.remove(entry)
                    heapq.heapify(self.heap)
                    self.cv.notify_all()
                raise

    def release(self, lane):
        with self.cv:
            self.busy.discard(lane)
            self.cv.notify_all()

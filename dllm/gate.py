# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 David Serrano Hernando and DLLM contributors
"""Admission queue with per-model priorities (0.41.0).

Each loaded model has a number of "lanes" (llama-server's parallel slots: the `parallel` setting, 4 by default).
A request occupies a lane while it is served; if none are free, it waits in a queue ordered by priority (1 = the
first; within the same priority, by arrival order). So whoever has priority overtakes the other waiting requests
and the queue stops being llama-server's internal FIFO. The lane also serves as session affinity: a conversation
goes back to the same lane if it is free (it reuses that slot's context cache). Standard library only."""
import collections
import heapq
import itertools
import threading
import time

DEFAULT_PRIORITY = 5
MIN_PRIORITY, MAX_PRIORITY = 1, 9


class GateTimeout(Exception):
    """The request waited in the queue longer than allowed."""

    def __init__(self, waited, ahead):
        super().__init__(f"{waited:.0f} s in the queue")
        self.waited, self.ahead = waited, ahead


class PriorityGate:
    def __init__(self, capacity=4):
        self.cv = threading.Condition()
        self.capacity = max(1, int(capacity))
        self.busy = set()            # busy lanes
        self.heap = []               # (priority, arrival number, ticket)
        self.seq = itertools.count()
        self.waits = collections.deque(maxlen=200)   # seconds the last requests waited
        self.served = 0

    # ------------------------------------------------------------ state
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

    # ------------------------------------------------------------ usage
    def _free_lane(self, prefer):
        if prefer is not None and prefer < self.capacity and prefer not in self.busy:
            return prefer
        for i in range(self.capacity):
            if i not in self.busy:
                return i
        return None

    def acquire(self, priority=DEFAULT_PRIORITY, timeout=300.0, prefer=None, on_wait=None):
        """Waits for its turn and returns the lane. `prefer`: lane this session occupied (if it is free). `on_wait(
        seconds, ahead)` is called every ~0.5 s while waiting. Raises GateTimeout if `timeout` s pass."""
        priority = min(MAX_PRIORITY, max(MIN_PRIORITY, int(priority)))
        ticket = object()
        t0 = time.time()
        with self.cv:
            entry = (priority, next(self.seq), ticket)
            heapq.heappush(self.heap, entry)
            try:
                while True:
                    if self.heap[0][2] is ticket:       # I am first in the queue
                        lane = self._free_lane(prefer)
                        if lane is not None:
                            heapq.heappop(self.heap)
                            self.busy.add(lane)
                            self.waits.append(time.time() - t0)
                            self.served += 1
                            self.cv.notify_all()       # the next one in the queue may also have a free lane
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

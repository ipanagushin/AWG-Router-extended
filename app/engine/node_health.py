"""Unmarked checks from the server namespace, independent of exit selection."""
from __future__ import annotations

import json
import subprocess
import threading
import time
from collections import deque

from .. import system
from ..probe import TARGETS, valid_reply_count
from .diag import PROBE
from .probe_worker import ProbeWorker, persistent

EVERY = 30
MAX_AGE = 100
EXIT_OFFSET = 5  # seconds after reconciliation, outside the usual exit check burst


class NodeMonitor:
    def __init__(self):
        self.lock = threading.Lock()
        self.worker = ProbeWorker()
        self.key = None
        self.running = False
        self.started = -float("inf")
        self.samples: deque[dict] = deque(maxlen=2)
        self.known_path = False
        self.hold = False

    def _publish(self, sample: dict, now: float) -> None:
        previous = self.samples[-1] if self.samples else None
        partial = 0 < sample["tls"][0] < sample["tls"][1]
        repeated = bool(partial and previous and 0 <= now - previous["at"] <= 2 * EVERY
                        and 0 < previous["tls"][0] < previous["tls"][1])
        self.samples.append({**sample, "at": now, "repeated": repeated})
        if sample["tls"][0]:
            self.known_path = True

    def _run(self, target: system.Target, key: str, delay: int = 0) -> None:
        try:
            if delay:
                time.sleep(delay)
                with self.lock:
                    if self.key != key or target.key != key:
                        return
            if persistent(target):
                sample = self.worker.request(target, {"direct": True}, 7)
            else:
                p = target.ns(["python3", "-IS", PROBE, "0", "--node-health"], check=False, timeout=7)
                sample = json.loads(p.stdout) if p.returncode == 0 else None
            if isinstance(sample, dict):
                latency = sample["latency_ms"]
                slowest = sample.get("max_latency_ms")
                if (valid_reply_count(sample["tls"], len(TARGETS))
                        and isinstance(sample["route_missing"], bool)
                        and (latency is None or type(latency) is int and latency >= 0)
                        and (slowest is None or type(slowest) is int and latency is not None and slowest >= latency)
                        and ("tls_ms" not in sample or _valid_timings(sample))):
                    with self.lock:
                        if self.key == key:
                            self._publish(sample, time.time())
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, system.SysError):
            pass
        finally:
            with self.lock:
                self.running = False

    def update(self, target: system.Target, exits: list[dict], *, demo: bool = False, stagger: bool = False) -> dict:
        now, elapsed = time.time(), time.monotonic()
        with self.lock:
            if self.key != target.key:
                self.key = target.key
                self.samples.clear()
                self.known_path = self.hold = False
                self.started = -float("inf")
            if demo and isinstance(target, system.DemoTarget):
                if elapsed - self.started >= EVERY:
                    self._publish({"tls": [2, 2], "tls_ms": [24, 48], "latency_ms": 24, "max_latency_ms": 48,
                                   "route_missing": False}, now)
                    self.started = elapsed
            elif not demo and not self.running and elapsed - self.started >= EVERY:
                self.started = elapsed
                self.running = True
                try:
                    delay = EXIT_OFFSET if stagger else 0
                    threading.Thread(target=self._run, args=(target, self.key, delay), name="node-health", daemon=True).start()
                except RuntimeError:
                    self.running = False
            return self._view(exits, now)

    def _view(self, exits: list[dict], now: float) -> dict:
        samples = [s for s in self.samples if 0 <= now - s["at"] <= MAX_AGE]
        if not samples:
            self.hold = False
            return {"status": "checking", "hold": False}
        last = samples[-1]
        replies, sent = last["tls"]
        missing = not replies and len(samples) == 2 and not samples[0]["tls"][0]
        no_route = missing and all(s["route_missing"] for s in samples)
        endpoints: dict[str, bool] = {}
        for sample in exits:
            endpoint = sample.get("_endpoint")
            if (endpoint and 0 <= now - sample["at"] <= MAX_AGE and sample["at"] >= samples[0]["at"] - 10
                    and (tls := sample.get("tls")) and tls[1]):
                endpoints[endpoint] = endpoints.get(endpoint, False) or bool(tls[0])
        responding = sum(endpoints.values())
        affected = len(endpoints) - responding
        working = responding >= 2 and responding > affected
        shared = missing and self.known_path and affected >= 2 and affected > responding
        if replies:
            self.hold = self.hold and not (len(samples) == 2 and samples[0]["tls"][0])
            status = "recovering" if self.hold else "ok" if replies == sent else "partial"
        else:
            self.hold = not working and (self.hold or shared or (no_route and self.known_path))
            status = "route" if no_route else "shared" if self.hold else "direct" if missing else "confirming"
        return {**last, "status": status, "hold": self.hold, "affected": affected if self.hold else 0}


def _valid_timings(sample: dict) -> bool:
    values = sample["tls_ms"]
    if not isinstance(values, list) or len(values) != len(TARGETS):
        return False
    timings = [ms for ms in values if ms is not None]
    return (len(timings) == sample["tls"][0] and sample["tls"][1] == len(TARGETS)
            and all(type(ms) is int and ms >= 0 for ms in timings)
            and min(timings, default=None) == sample["latency_ms"]
            and max(timings, default=None) == sample.get("max_latency_ms"))

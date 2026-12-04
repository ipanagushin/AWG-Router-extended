"""Bounded journal of group route decisions, kept separately from traffic and backups."""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import threading
import time
from collections import Counter, deque
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path

log = logging.getLogger("awgr.balance_journal")
DAY = 86400
KEEP_DAYS = 30
MAX_DAY_BYTES = 1024 * 1024
FILE = re.compile(r"(\d{4}-\d{2}-\d{2})\.jsonl")


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


class BalanceJournal:
    def __init__(self, path: str):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.day = ""
        self.recent: deque[dict] = deque(maxlen=12)
        self.related_recent: dict[str, deque[dict]] = {}
        self.group_recent: dict[str, deque[dict]] = {}
        self.counts: Counter = Counter()
        self.local_rollups: dict[int, tuple[Counter, dict[str, deque[dict]]]] = {}

    def _files(self) -> list[Path]:
        if not self.path.is_dir():
            return []
        return sorted(p for p in self.path.iterdir() if FILE.fullmatch(p.name))

    @staticmethod
    def _rows(path: Path) -> list[dict]:
        if not path.exists():
            return []
        rows = []
        with path.open("rb") as f:
            for line in f:
                try:
                    row = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(row, dict) and isinstance(row.get("at"), (float, int)):
                    rows.append(row)
        return rows

    def _count(self, row: dict, counts: Counter, delta: int = 1) -> None:
        if row.get("status") != "applied":
            return
        owner = row.get("group")
        src, dst = row.get("from"), row.get("to")
        source, destination = row.get("from_owner"), row.get("to_owner")
        if src and dst and source == owner and destination != owner:
            counts[owner, "to_pool"] += delta
        elif src and dst and source != owner and destination == owner:
            counts[owner, "to_own"] += delta
        if dst and destination and destination != owner:
            counts[destination, "guests"] += delta
            if isinstance(dst, str):
                counts[destination, "guest_exit:" + dst] += delta

    def _remember(self, row: dict) -> None:
        if "checkpoint" in row:
            if _day(row["at"]) == self.day and isinstance(row["checkpoint"], list):
                for item in row["checkpoint"]:
                    if not isinstance(item, list) or len(item) != 3:
                        continue
                    owner, name, count = item
                    if (owner is None or isinstance(owner, str)) and isinstance(name, str) \
                            and (name in ("to_pool", "to_own", "guests") or name.startswith("guest_exit:")) \
                            and isinstance(count, int) and count >= 0:
                        self.counts[owner, name] += count
            return
        self.recent.append(row)
        owners = {row[key] for key in ("group", "from_owner", "to_owner") if isinstance(row.get(key), str)}
        for owner in owners:
            self.related_recent.setdefault(owner, deque(maxlen=self.recent.maxlen)).append(row)
        if _day(row["at"]) == self.day:
            self._count(row, self.counts)
            self._remember_transition(row, self.group_recent)

    @staticmethod
    def _remember_transition(row: dict, recent: dict[str, deque[dict]]) -> None:
        owner = row.get("group")
        if owner and row.get("status") == "applied" and row.get("from") and row.get("to") \
                and (row.get("from_owner") == owner) != (row.get("to_owner") == owner):
            recent.setdefault(owner, deque(maxlen=8)).append(row)

    def _rotate(self, now: float) -> None:
        today = _day(now)
        if self.day == today:
            return
        oldest = _day(now - (KEEP_DAYS - 1) * DAY)
        paths = []
        for path in self._files():
            if path.stem < oldest:
                path.unlink(missing_ok=True)
            elif path.stem <= today:
                paths.append(path)
        self.day = today
        self.counts.clear()
        self.recent.clear()
        self.related_recent.clear()
        self.group_recent.clear()
        self.local_rollups.clear()
        # Only today's entries affect counters. Yesterday is enough for the preview across midnight.
        for path in paths[-2:]:
            for row in self._rows(path):
                self._remember(row)

    def append(self, rows: list[dict], now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self.lock:
            try:
                self._rotate(now)
                if not rows:
                    return
                self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
                path = self.path / f"{self.day}.jsonl"
                lines = [json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode() + b"\n"
                         for row in rows]
                size = sum(map(len, lines))
                if (path.stat().st_size if path.exists() else 0) + size > MAX_DAY_BYTES:
                    with path.open("rb") if path.exists() else io.BytesIO() as f:
                        old = [line for line in f if not line.startswith(b'{"checkpoint":')] + lines
                    keep, size = [], 0
                    for line in reversed(old):
                        if size + len(line) > MAX_DAY_BYTES * 3 // 4:
                            break
                        keep.append(line)
                        size += len(line)
                    totals = self.counts.copy()
                    for row in rows:
                        self._count(row, totals)
                    for line in keep:
                        try:
                            self._count(json.loads(line), totals, -1)
                        except (ValueError, KeyError):
                            continue
                    baseline = [[owner, name, n] for (owner, name), n in totals.items() if n > 0]
                    checkpoint = json.dumps({"checkpoint": baseline, "at": now}, separators=(",", ":")).encode() + b"\n"
                    temp = path.with_suffix(".tmp")
                    with os.fdopen(os.open(temp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), "wb") as f:
                        if size + len(checkpoint) <= MAX_DAY_BYTES:
                            f.write(checkpoint)
                        f.writelines(reversed(keep))
                    os.replace(temp, path)
                else:
                    with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600), "ab") as f:
                        f.writelines(lines)
                for row in rows:
                    self._remember(row)
                self.local_rollups.clear()
            except (OSError, ValueError):
                log.exception("balance journal write")

    def _activity_since(self, since: int | None) -> tuple[Counter, dict[str, deque[dict]]]:
        if since is None or (since % DAY == 0 and _day(since) == self.day):
            return self.counts, self.group_recent
        if since in self.local_rollups:
            return self.local_rollups[since]
        counts: Counter = Counter()
        recent: dict[str, deque[dict]] = {}
        try:
            for path in self._files():
                if _day(since) <= path.stem <= self.day:
                    for row in self._rows(path):
                        if row["at"] >= since and row.get("status") == "applied":
                            self._count(row, counts)
                            self._remember_transition(row, recent)
        except OSError:
            log.exception("balance journal local day")
        if len(self.local_rollups) >= 16:
            self.local_rollups.pop(next(iter(self.local_rollups)))
        self.local_rollups[since] = (counts, recent)
        return counts, recent

    def summary(self, owner: str | None, now: float | None = None, *, since: int | None = None) -> dict:
        self.append([], now)
        with self.lock:
            counts, _ = self._activity_since(since)
            if owner is not None:
                return {key: counts[owner, key] for key in ("to_pool", "to_own", "guests")}
            return {"recent": list(reversed(self.recent)),
                    **{key: sum(n for (_, name), n in counts.items() if name == key)
                       for key in ("to_pool", "to_own", "guests")}}

    def exit_activity(self, owner: str | None, *, since: int | None = None) -> tuple[dict[str, int], list[dict]]:
        with self.lock:
            counts, recent = self._activity_since(since)
            by_exit: Counter = Counter()
            for (group, key), count in counts.items():
                if key.startswith("guest_exit:") and (owner is None or group == owner):
                    by_exit[key.removeprefix("guest_exit:")] += count
            return dict(by_exit), list(reversed(recent.get(owner, ())))

    def recent_for(self, owner: str) -> list[dict]:
        with self.lock:
            return list(reversed(self.related_recent.get(owner, ())))

    def history(self, until: float, days: int, offset: int, count: int, project) -> list[dict]:
        cutoff = until - days * DAY
        with self.lock:
            paths = [path for path in self._files() if _day(cutoff) <= path.stem <= _day(until)]

        def visible():
            for path in reversed(paths):
                with self.lock:
                    rows = self._rows(path)
                for event in reversed(rows):
                    if cutoff <= event["at"] <= until and "checkpoint" not in event:
                        if (row := project(event)) is not None:
                            yield row
        return list(islice(visible(), offset, offset + count))

    def export(self, days: int, kind: str, now: float | None = None) -> bytes:
        now = time.time() if now is None else now
        with self.lock:
            self._rotate(now)
            cutoff = now - days * DAY
            paths = [p for p in self._files() if _day(cutoff) <= p.stem <= self.day]
            rows = [r for p in paths for r in self._rows(p) if cutoff <= r["at"] <= now and "checkpoint" not in r]
        if kind == "jsonl":
            return "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows).encode()
        fields = ("utc", "batch", "decided_at", "scope", "status", "group", "client", "client_name", "from", "from_name", "from_owner",
                  "to", "to_name", "to_owner", "reason", "selection", "candidates", "threshold_pct", "source_load_pct",
                  "destination_load_pct", "source_projected_pct", "destination_projected_pct", "source_latency_ms",
                  "source_loss_pct", "destination_latency_ms", "latency_threshold_ms", "sustained_seconds",
                  "active_on_source", "decision_from",
                  "own_candidates", "own_with_headroom", "error")
        out = io.StringIO(newline="")
        writer = csv.writer(out)
        writer.writerow(fields)
        for row in rows:
            values = [row.get(k) for k in fields]
            writer.writerow(["'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) else v
                             for v in values])
        return out.getvalue().encode("utf-8-sig")


def utc_stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds")

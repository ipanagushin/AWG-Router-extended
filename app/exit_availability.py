"""Short, durable timeline of observed transport and probe results."""
from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import closing
from pathlib import Path

STEP = 150
CELLS = 24
PERIODS = {"hour": STEP, "day": 3600}
KEEP = 25 * 3600
log = logging.getLogger("awgr.exit_availability")


def _result(pairs) -> int:
    replies = sent = 0
    for pair in pairs:
        if pair:
            replies += pair[0]
            sent += pair[1]
    return 0 if not sent else 3 if not replies else 2 if replies < sent else 1


def probe_signals(probe: dict, slow: bool) -> tuple[int, int, int, int]:
    tls = _result((probe.get("tls"),))
    return (0, _result((probe.get("endpoint"),)), max(tls, 2) if tls and slow else tls,
            _result(probe.get("udp") or ()))


def _overall(transport: int, icmp: int, tls: int, udp: int) -> int:
    if transport == 3 or (tls == 3 and udp in (0, 3)):
        return 3
    if max(icmp, tls, udp) >= 2:
        return 2
    return 1 if tls == 1 or udp == 1 else 0


class ExitAvailability:
    def __init__(self, path: str):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.seen: dict[tuple[int, str, str], tuple] = {}
        self.pruned = -1
        self.marked = -1

    def record(self, rows: list[tuple], now: float, *, node_hold: bool = False) -> None:
        """Store the worst measured state of each signal in a slot (0 means no observation)."""
        if not rows and not node_hold:
            return
        current = int(now) // STEP * STEP
        with self.lock:
            changes = {}
            for at, uid, owner, signals in rows:
                slot = int(at) // STEP * STEP
                key = (slot, uid, owner or "")
                before = changes.get(key, self.seen.get(key, (0, 0, 0, 0)))
                after = tuple(max(x, y) for x, y in zip(before, signals))
                if after != before:
                    changes[key] = after
            mark_hold = node_hold and self.marked != current
            if not changes and not mark_hold:
                return
            hour = current // 3600
            try:
                with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                    db.execute("""CREATE TABLE IF NOT EXISTS slots (
                        stamp INTEGER, exit TEXT, owner TEXT, transport INTEGER, icmp INTEGER, tls INTEGER, udp INTEGER,
                        PRIMARY KEY (exit, stamp, owner)
                    ) WITHOUT ROWID""")
                    db.execute("CREATE TABLE IF NOT EXISTS node_holds (stamp INTEGER PRIMARY KEY)")
                    if mark_hold:
                        db.execute("INSERT OR IGNORE INTO node_holds VALUES (?)", (current,))
                    db.executemany("""INSERT INTO slots VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT DO UPDATE SET transport=max(transport, excluded.transport),
                        icmp=max(icmp, excluded.icmp), tls=max(tls, excluded.tls), udp=max(udp, excluded.udp)""",
                        ((stamp, uid, owner, *values) for (stamp, uid, owner), values in changes.items()))
                    if hour != self.pruned:
                        db.execute("DELETE FROM slots WHERE stamp < ?", (current - KEEP,))
                        db.execute("DELETE FROM node_holds WHERE stamp < ?", (current - KEEP,))
                self.pruned = hour
                if mark_hold:
                    self.marked = current
                self.seen.update(changes)
                self.seen = {key: values for key, values in self.seen.items() if key[0] >= current - 600}
            except sqlite3.Error:
                log.exception("exit availability write")

    def view(self, uid: str, owner: str | None, period: str, now: float) -> dict:
        step = PERIODS[period]
        end = int(now) // step * step
        start = end - (CELLS - 1) * step
        cells = [[0, 0, 0, 0] for _ in range(CELLS)]
        intervals = []
        latest = int(now) // STEP * STEP
        for stamp in range(start, end + step, step):
            elapsed = min(step // STEP, (latest - stamp) // STEP + 1)
            intervals.append({"overall": [elapsed, 0, 0, 0], "signals": [[elapsed, 0, 0, 0] for _ in range(4)],
                              "node_hold": False})
        if self.path.is_file():
            try:
                with closing(sqlite3.connect(self.path, timeout=1)) as db:
                    rows = db.execute("""SELECT stamp, max(transport), max(icmp), max(tls), max(udp)
                        FROM slots WHERE exit = ? AND stamp BETWEEN ? AND ? AND (? IS NULL OR owner = ?)
                        GROUP BY stamp""", (uid, start, latest, owner, owner))
                    for stamp, *signals in rows:
                        index = (stamp - start) // step
                        cells[index] = [max(a, b) for a, b in zip(cells[index], signals)]
                        interval = intervals[index]
                        for counts, state in zip([interval["overall"], *interval["signals"]],
                                                 [_overall(*signals), *signals]):
                            if state:
                                counts[0] -= 1
                                counts[state] += 1
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='node_holds'").fetchone():
                        for (stamp,) in db.execute("SELECT stamp FROM node_holds WHERE stamp BETWEEN ? AND ?",
                                                   (start, latest)):
                            intervals[(stamp - start) // step]["node_hold"] = True
            except sqlite3.Error:
                log.exception("exit availability read")
        return {"start": start, "step": step, "resolution": STEP, "cells": cells, "intervals": intervals}

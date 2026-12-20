"""Short, durable timeline of observed transport and probe results."""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

STEP = 150
CELLS = 24
PERIODS = {"hour": STEP, "day": 3600}
PREVIEW_STEP = 600
PREVIEW_CELLS = 6
KEEP = 25 * 3600
log = logging.getLogger("awgr.exit_availability")


def _result(pairs) -> int:
    replies = sent = 0
    for pair in pairs:
        if pair:
            replies += pair[0]
            sent += pair[1]
    return 0 if not sent else 3 if not replies else 2 if replies < sent else 1


def observed_icmp(probe: dict) -> list[int] | None:
    """Zero replies become loss once this endpoint has responded to ICMP."""
    pair = probe.get("endpoint")
    return pair if pair and (pair[0] or probe.get("endpoint_loss_pct") is not None) else None


def probe_signals(probe: dict, slow: bool) -> tuple[int, int, int, int]:
    tls = _result((probe.get("tls"),))
    return (0, _result((observed_icmp(probe),)), max(tls, 2) if tls and slow else tls,
            _result(probe.get("udp") or ()))


def transport_observation(health: dict) -> dict | None:
    if health.get("kind") == "socks5":
        return {"kind": "socks5", "state": health.get("state"), "at": health.get("check_at")}
    if "handshake_age" in health:
        return {"kind": "awg", "state": health.get("state"), "at": health.get("handshake_at")}
    return None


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
        self.sample_times: dict[tuple[int, str, str], float] = {}
        self.rounds_seen: set[tuple[str, float, str]] = set()
        self.pruned = -1
        self.marked = -1

    def record(self, rows: list[tuple], now: float, *, node_hold: bool = False, samples: Sequence[tuple] = ()) -> None:
        """Store interval outcomes and the individual completed path checks."""
        if not rows and not node_hold and not samples:
            return
        current = int(now) // STEP * STEP
        with self.lock:
            changes = {}
            for at, uid, owner, signals in rows:
                slot = int(at) // STEP * STEP
                key = (slot, uid, owner or "")
                before = changes.get(key, self.seen.get(key, (0, 0, 0, 0, 0)))
                after = tuple(max(x, y) for x, y in zip(before, (*signals, _overall(*signals))))
                if after != before:
                    changes[key] = after
            details = {}
            rounds = {}
            for at, uid, owner, sample in samples:
                key = (int(at) // STEP * STEP, uid, owner or "")
                round_key = (uid, at, owner or "")
                if round_key not in self.rounds_seen:
                    probe = sample.get("probe") or {}
                    state = _overall(*probe_signals(probe, "latency" in (sample.get("issues") or ())))
                    if state and now - KEEP <= at <= now:
                        payload = sample
                        if state == 1 and not sample.get("load"):
                            latency = probe.get("latency_ms")
                            payload = {"probe": {"latency_ms": latency}} if latency is not None else None
                        rounds[round_key] = (key[0], state, payload)
                before = details[key][0] if key in details else self.sample_times.get(key, 0)
                if at > before:
                    details[key] = (at, sample)
            mark_hold = node_hold and self.marked != current
            if not changes and not mark_hold and not details and not rounds:
                return
            hour = current // 3600
            try:
                with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("""CREATE TABLE IF NOT EXISTS slots (
                        stamp INTEGER, exit TEXT, owner TEXT, transport INTEGER, icmp INTEGER, tls INTEGER, udp INTEGER,
                        PRIMARY KEY (exit, stamp, owner)
                    ) WITHOUT ROWID""")
                    # Preserve the overall outcome of individual samples. Independent TLS and UDP
                    # failures in a slot cannot be combined into a simultaneous failure.
                    db.execute("""CREATE TABLE IF NOT EXISTS slot_overall (
                        stamp INTEGER, exit TEXT, owner TEXT, state INTEGER,
                        PRIMARY KEY (exit, stamp, owner)
                    ) WITHOUT ROWID""")
                    db.execute("""CREATE TABLE IF NOT EXISTS slot_samples (
                        stamp INTEGER, exit TEXT, owner TEXT, observed REAL, payload TEXT,
                        PRIMARY KEY (exit, stamp, owner)
                    ) WITHOUT ROWID""")
                    db.execute("""CREATE TABLE IF NOT EXISTS probe_rounds (
                        exit TEXT, observed REAL, owner TEXT, stamp INTEGER, state INTEGER, payload TEXT,
                        PRIMARY KEY (exit, observed, owner)
                    ) WITHOUT ROWID""")
                    db.execute("CREATE INDEX IF NOT EXISTS probe_rounds_by_owner ON probe_rounds (owner, observed)")
                    db.execute("CREATE TABLE IF NOT EXISTS node_holds (stamp INTEGER PRIMARY KEY)")
                    if mark_hold:
                        db.execute("INSERT OR IGNORE INTO node_holds VALUES (?)", (current,))
                    # Preserve the old rollup before a new sample updates a legacy slot.
                    db.create_function("exit_outcome", 4, _overall, deterministic=True)
                    db.executemany("""INSERT OR IGNORE INTO slot_overall
                        SELECT stamp, exit, owner, exit_outcome(transport, icmp, tls, udp) FROM slots
                        WHERE stamp = ? AND exit = ? AND owner = ?""",
                        (key for key in changes if key not in self.seen))
                    db.executemany("""INSERT INTO slots VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT DO UPDATE SET transport=max(transport, excluded.transport),
                        icmp=max(icmp, excluded.icmp), tls=max(tls, excluded.tls), udp=max(udp, excluded.udp)""",
                        ((stamp, uid, owner, *values[:4]) for (stamp, uid, owner), values in changes.items()))
                    db.executemany("""INSERT INTO slot_overall VALUES (?, ?, ?, ?)
                        ON CONFLICT DO UPDATE SET state=max(state, excluded.state)""",
                        ((stamp, uid, owner, values[4]) for (stamp, uid, owner), values in changes.items()))
                    db.executemany("""INSERT INTO slot_samples VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT DO UPDATE SET observed=excluded.observed, payload=excluded.payload
                        WHERE excluded.observed > slot_samples.observed""",
                        ((*key, at, json.dumps(sample, separators=(",", ":"), allow_nan=False))
                         for key, (at, sample) in details.items()))
                    # The same result can appear in many reconciliations and again after a restart.
                    db.executemany("INSERT OR IGNORE INTO probe_rounds VALUES (?, ?, ?, ?, ?, ?)",
                                   ((*key, stamp, state, json.dumps(sample, separators=(",", ":"), allow_nan=False)
                                     if sample is not None else None) for key, (stamp, state, sample) in rounds.items()))
                    if hour != self.pruned:
                        db.execute("DELETE FROM slots WHERE stamp < ?", (current - KEEP,))
                        db.execute("DELETE FROM slot_overall WHERE stamp < ?", (current - KEEP,))
                        db.execute("DELETE FROM slot_samples WHERE stamp < ?", (current - KEEP,))
                        db.execute("DELETE FROM probe_rounds WHERE observed < ?", (current - KEEP,))
                        db.execute("DELETE FROM node_holds WHERE stamp < ?", (current - KEEP,))
                self.pruned = hour
                if mark_hold:
                    self.marked = current
                self.seen.update(changes)
                self.seen = {key: values for key, values in self.seen.items() if key[0] >= current - 600}
                self.sample_times.update({key: at for key, (at, _) in details.items()})
                self.sample_times = {key: at for key, at in self.sample_times.items() if key[0] >= current - 600}
                self.rounds_seen.update(rounds)
                self.rounds_seen = {key for key in self.rounds_seen if key[1] >= current - 600}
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
                    db.execute("BEGIN")
                    db.create_function("exit_outcome", 4, _overall, deterministic=True)
                    tables = _tables(db)
                    has_overall = "slot_overall" in tables
                    legacy = "exit_outcome(s.transport, s.icmp, s.tls, s.udp)"
                    overall = f"coalesce(o.state, {legacy})" if has_overall else legacy
                    join = "LEFT JOIN slot_overall AS o USING (exit, stamp, owner)" if has_overall else ""
                    rows = db.execute(f"""SELECT s.stamp, max(s.transport), max(s.icmp), max(s.tls), max(s.udp), max({overall})
                        FROM slots AS s {join} WHERE s.exit = ? AND s.stamp BETWEEN ? AND ?
                        AND (? IS NULL OR s.owner = ?) GROUP BY s.stamp""", (uid, start, latest, owner, owner))
                    for stamp, transport, icmp, tls, udp, outcome in rows:
                        signals = (transport, icmp, tls, udp)
                        index = (stamp - start) // step
                        cells[index] = [max(a, b) for a, b in zip(cells[index], signals)]
                        interval = intervals[index]
                        for counts, state in zip([interval["overall"], *interval["signals"]],
                                                 [outcome, *signals]):
                            if state:
                                counts[0] -= 1
                                counts[state] += 1
                    if "node_holds" in tables:
                        for (stamp,) in db.execute("SELECT stamp FROM node_holds WHERE stamp BETWEEN ? AND ?",
                                                   (start, latest)):
                            intervals[(stamp - start) // step]["node_hold"] = True
                    if "slot_samples" in tables:
                        samples = db.execute("""SELECT slot, payload FROM (
                            SELECT (stamp - ?) / ? AS slot, payload,
                                row_number() OVER (PARTITION BY (stamp - ?) / ? ORDER BY observed DESC, owner) AS rank
                            FROM slot_samples WHERE exit = ? AND stamp BETWEEN ? AND ?
                                AND observed <= ? AND (? IS NULL OR owner = ?)
                            ) WHERE rank = 1""", (start, step, start, step, uid, start, latest, now, owner, owner))
                        for index, payload in samples:
                            try:
                                sample = json.loads(payload)
                                if isinstance(sample, dict):
                                    intervals[index]["sample"] = sample
                            except (ValueError, TypeError):
                                log.warning("invalid exit availability sample")
                    for _, index, field, state, count in _distribution(db, tables, owner, start, step, now, uid):
                        _count_outcomes(intervals[index], field, state, count)
                    if "probe_rounds" in tables:
                        examples = db.execute("""SELECT slot, payload FROM (
                            SELECT (stamp - :start) / :step AS slot, payload,
                                row_number() OVER (PARTITION BY (stamp - :start) / :step
                                                  ORDER BY state DESC, observed DESC, owner) AS rank
                            FROM probe_rounds WHERE exit = :uid AND observed BETWEEN :start AND :now
                                AND (:owner IS NULL OR owner = :owner) AND state > 1
                            ) WHERE rank = 1""", dict(uid=uid, owner=owner, start=start, step=step, now=now))
                        for index, payload in examples:
                            intervals[index]["example"] = json.loads(payload)
            except sqlite3.Error:
                log.exception("exit availability read")
        return {"start": start, "until": int(now), "step": step, "resolution": STEP, "cells": cells, "intervals": intervals}

    def last_hour(self, uids: list[str], owner: str, now: float) -> dict:
        start = now - PREVIEW_STEP * PREVIEW_CELLS
        series = {uid: [{} for _ in range(PREVIEW_CELLS)] for uid in uids}
        if series and self.path.is_file():
            with closing(sqlite3.connect(self.path, timeout=1)) as db:
                db.execute("BEGIN")
                db.create_function("exit_outcome", 4, _overall, deterministic=True)
                for uid, index, field, state, count in _distribution(db, _tables(db), owner, start, PREVIEW_STEP, now):
                    if (intervals := series.get(uid)) is not None:
                        _count_outcomes(intervals[min(index, PREVIEW_CELLS - 1)], field, state, count)
        return {"start": start, "until": now, "step": PREVIEW_STEP, "exits": series}

    def interval_details(self, uid: str, owner: str | None, start: int, step: int, now: float) -> list[dict]:
        """Return recorded checks in order, preserving older summaries and gaps."""
        end = start + step
        latest = min(int(now) // STEP * STEP, end - STEP)
        entries = []
        round_states: dict[tuple[int, str], int] = {}
        measured = set()
        if self.path.is_file():
            params = dict(uid=uid, owner=owner, start=start, end=end, latest=latest, now=now)
            with closing(sqlite3.connect(self.path, timeout=1)) as db:
                db.execute("BEGIN")
                tables = _tables(db)
                if "probe_rounds" in tables:
                    # The exact slot snapshot retains the full healthy sample and may also
                    # supply latency for rounds recorded before it was stored separately.
                    join = ("LEFT JOIN slot_samples s ON s.exit=r.exit AND s.stamp=r.stamp "
                            "AND s.owner=r.owner AND s.observed=r.observed") if "slot_samples" in tables else ""
                    payload = ("CASE WHEN r.state = 1 THEN coalesce(s.payload, r.payload) "
                               "ELSE coalesce(r.payload, s.payload) END") if join else "r.payload"
                    for at, stamp, recorded_owner, state, raw in db.execute(f"""
                        SELECT r.observed, r.stamp, r.owner, r.state, {payload}
                        FROM probe_rounds r {join}
                        WHERE r.exit=:uid AND r.observed>=:start AND r.observed<:end
                            AND r.observed<=:now AND (:owner IS NULL OR r.owner=:owner)""", params):
                        key = (stamp, recorded_owner)
                        round_states[key] = max(state, round_states.get(key, 0))
                        measured.add(stamp)
                        entry = {"at": at, "state": state}
                        try:
                            sample = json.loads(raw) if raw else None
                        except (TypeError, ValueError):
                            log.warning("invalid exit availability round")
                            sample = None
                        if isinstance(sample, dict):
                            entry["sample"] = sample
                            probe = sample.get("probe") or {}
                            slow = "latency" in (sample.get("issues") or ())
                            entry["signals"] = probe_signals(probe, slow)
                            if slow and (tls := probe.get("tls")) and tls[0] == tls[1]:
                                entry["slow"] = True
                            if probe.get("latency_ms") is not None:
                                entry["latency_ms"] = probe["latency_ms"]
                        entries.append(entry)
                if "slots" in tables:
                    db.create_function("exit_outcome", 4, _overall, deterministic=True)
                    legacy = "exit_outcome(transport, icmp, tls, udp)"
                    join = "LEFT JOIN slot_overall USING (exit, stamp, owner)" if "slot_overall" in tables else ""
                    outcome = f"coalesce(state, {legacy})" if join else legacy
                    for stamp, recorded_owner, state, *signals in db.execute(f"""
                        SELECT stamp, owner, {outcome}, transport, icmp, tls, udp FROM slots {join}
                        WHERE exit=:uid AND stamp BETWEEN :start AND :latest
                            AND (:owner IS NULL OR owner=:owner)""", params):
                        if state <= round_states.get((stamp, recorded_owner), 0):
                            continue
                        measured.add(stamp)
                        entries.append({"at": stamp, "until": min(stamp + STEP, now), "state": state,
                                        "signals": signals, "summary": True})
        entries.extend({"at": stamp, "until": min(stamp + STEP, now), "state": 0}
                       for stamp in range(start, latest + STEP, STEP) if stamp not in measured)
        return sorted(entries, key=lambda entry: (entry["at"], not entry.get("summary", False)))


def _tables(db) -> set[str]:
    return {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _count_outcomes(summary, field, state, count) -> None:
    summary.setdefault(field, [0, 0, 0])[state - 1] += count


def _distribution(db, tables, owner, start, step, now, uid=None):
    """Keep exact round counts separate from old summaries and transport-only outcomes."""
    scope = (" AND exit = :uid" if uid is not None else "") + (" AND owner = :owner" if owner is not None else "")
    params = dict(start=start, step=step, now=now, owner=owner, uid=uid)
    round_states = {}
    if "probe_rounds" in tables:
        for exit_id, stamp, recorded_owner, state, index, count in db.execute(f"""
            SELECT exit, stamp, owner, state, cast((observed - :start) / :step AS integer) AS bucket, count(*)
            FROM probe_rounds
            WHERE observed BETWEEN :start AND :now {scope}
            GROUP BY exit, stamp, owner, state, bucket""", params):
            key = (exit_id, stamp, recorded_owner)
            round_states[key] = max(state, round_states.get(key, 0))
            yield exit_id, index, "checks", state, count
    if "slots" not in tables:
        return
    legacy = "exit_outcome(transport, icmp, tls, udp)"
    join = "LEFT JOIN slot_overall USING (exit, stamp, owner)" if "slot_overall" in tables else ""
    outcome = f"coalesce(state, {legacy})" if join else legacy
    for exit_id, stamp, recorded_owner, state in db.execute(f"""
        SELECT exit, stamp, owner, {outcome} FROM slots {join}
        WHERE stamp BETWEEN :start AND :now {scope}""", params):
        if state > round_states.get((exit_id, stamp, recorded_owner), 0):
            yield exit_id, int((stamp - start) // step), "aggregated", state, 1

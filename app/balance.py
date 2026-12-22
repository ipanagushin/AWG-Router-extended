"""Балансировка: клиенты «как у всех» распределяются по рабочим выходам балансировки вместо выхода
по умолчанию. Только расчёт — без команд; результат движок кладёт в правила nftables (Sticky).

Скорости выходов и клиентов — сглаженные приращения учёта трафика (Traffic.take_recent).
Загрузка выхода — доля от его ограничения скорости (большая из двух сторон). Выход без
ограничения считается таким же мощным, как самый мощный из ограниченных участников; если
ограничений нет ни у кого — у всех одинаковая условная мощность NOMINAL, то есть сравниваются
просто Мбит/с.

  * клиент без выхода (новый или его выход выпал: упал, выключен, исчерпал квоту, снят с
    балансировки) — сразу на самый свободный выход; при равной загрузке (ночью все около нуля) —
    туда, где меньше активных клиентов, затем меньше клиентов вообще (с поправкой на мощность);
  * перекос: перенос одного активного клиента с самого загруженного выхода снизил бы его загрузку
    хотя бы на (1 − GAIN) и не перегрузил бы другой выход. Перекос должен держаться SUSTAIN секунд;
    переносов — не чаще одного за STEP, одного клиента — не чаще раза в CLIENT_PAUSE. Перенос не
    рвёт открытые соединения (ct mark, nftgen.Sticky): через новый выход идут только новые.
"""
from __future__ import annotations

import math
from collections import deque

TAU = 30.0               # сглаживание скорости, с
ACTIVE_BPS = 20_000      # клиент активен: больше 20 КБ/с хотя бы в одну сторону
BUSY_BPS = 250_000       # перекос не считаем, пока самый загруженный выход везёт меньше 2 Мбит/с
GAIN = 0.85              # перенос должен снизить загрузку самого загруженного выхода хотя бы на 15 %
SUSTAIN = 120            # перекос держится столько секунд — переносим
STEP = 180               # не чаще одного переноса за столько секунд
CLIENT_PAUSE = 600       # одного клиента — не чаще раза в 10 минут
NOMINAL = 100.0          # Мбит/с: условная мощность, когда ограничений нет ни у одного участника
MAX_GAP = 120            # пауза между замерами больше — замер не считаем (панель стояла)
QUANT = 0.05             # загрузки, отличающиеся меньше чем на 5 %, считаются равными
GROUP_DEFAULTS = {"group_load": 85, "group_latency": 500, "group_samples": 2, "group_loss": 25, "node_guard": True}
GROUP_RANGES = {"group_load": (50, 100), "group_latency": (50, 5000), "group_samples": (1, 5), "group_loss": (1, 100)}
GROUP_PREFERENCES = ("normal", "preferred", "standby")
SOLO_CAPACITY = .95  # A single active peer near its own exit's cap can inflate latency probes.
USABLE_QUALITY = ("stable", "slow", "lossy")
QUALITY_RANK = {"stable": 0, "checking": 1, "slow": 2, "lossy": 3, "unreachable": 4}
LOSS_THRESHOLD = GROUP_DEFAULTS["group_loss"]


def load_band(ratio):
    return sum(ratio >= threshold for threshold in (.2, .5, .8))


def improves_delay(source, destination, rates, threshold):
    """Only leave a slow usable path for meaningful relief with room for this client."""
    if source.get("quality") != "slow":
        return True
    if destination.get("pending_probe"):
        return False
    if source.get("latency_ms") is None:
        return True
    known = [rate / _bps(destination[key]) for key, rate in zip(("up", "down"), rates) if destination.get(key)]
    if any(load >= threshold for load in known):
        return False
    current = source.get("latency_ms")
    estimates = [destination.get("latency_ms")]
    if len(known) == 2:
        estimates.append(destination.get("profile", {}).get(load_band(max(known))))
    return all(ms is None or ms <= min(current - 20, current * GAIN) for ms in estimates)


def sample_loss(sample: dict) -> int:
    replies, requests = sample.get("tls") or (0, 0)
    if replies >= requests:
        # ICMP and QUIC version-negotiation replies may be filtered or rate-limited independently.
        return 0
    return max(sample.get("udp_loss_pct") or 0, sample.get("endpoint_loss_pct") or 0)


def _sample_quality(sample, latency: int, loss: int) -> str:
    ms = sample.get("latency_ms") if isinstance(sample, dict) else sample
    if ms is None:
        # A UDP reply proves that the exit can still carry traffic, even when both TLS checks fail.
        return "lossy" if isinstance(sample, dict) and any(
            pair and pair[0] for pair in sample.get("udp") or ()) else "unreachable"
    if isinstance(sample, dict) and sample_loss(sample) >= loss:
        return "lossy"
    assessment = sample.get("_assessment", {}) if isinstance(sample, dict) else {}
    slow = assessment["slow"] if assessment.get("limit") == latency else ms > latency
    return "slow" if slow else "stable"


def group_quality(samples: tuple, previous: str, latency: int, count: int, loss: int = LOSS_THRESHOLD) -> str:
    window = samples[-count:]
    if not window:
        return "checking"
    states = [_sample_quality(sample, latency, loss) for sample in window]
    if (previous == "checking" and states[-1] == "stable") or states == ["stable"] * count:
        return "stable"
    if len(window) == count and "stable" not in states:
        if all(state == "unreachable" for state in states):
            return "unreachable"
        return "lossy" if "lossy" in states and "slow" not in states else "slow"
    return previous


def _bps(mbit: float) -> float:
    return mbit * 1_000_000 / 8


def eligible(member: dict, pk: str | None) -> bool:
    clients = member.get("allowed_clients")
    return clients is None or pk in clients


def manual_eligible(member: dict, pk: str) -> bool:
    return member.get("quality", "stable") in USABLE_QUALITY and eligible(member, pk)


class Balancer:
    def __init__(self):
        self.exit_rate: dict[str, list[float]] = {}            # выход → [от клиентов, к клиентам], байт/с
        self.client_rate: dict[tuple[str, str], list[float]] = {}   # (клиент, выход) → то же
        self.assign: dict[str, str] = {}       # клиент → id выхода
        self.moved: dict[str, float] = {}      # клиент → когда переносили
        self.manual: set[str] = set()
        self._measured = deque(maxlen=16)
        self._last: float | None = None
        self._imb_since: float | None = None
        self._last_move = 0.0
        self.last_move: dict | None = None     # {"pk", "from", "to", "at"} — для журнала

    # ------------------------------------------------------------ скорости
    def feed(self, deltas: dict[tuple[str, str | None], list[int]], now: float) -> None:
        """Прирост байт по (выход, клиент) с прошлого вызова → сглаженные скорости."""
        last, self._last = self._last, now
        if last is None or not 0 < now - last <= MAX_GAP:
            if last != now:
                self._measured.clear()
            return
        dt = now - last
        a = 1 - math.exp(-dt / TAU)
        per_exit: dict[str, list[int]] = {}
        per_client: dict[tuple[str, str], list[int]] = {}
        for (out, pk), d in deltas.items():
            e = per_exit.setdefault(out, [0, 0])
            e[0] += d[0]
            e[1] += d[1]
            if pk:
                c = per_client.setdefault((pk, out), [0, 0])
                c[0] += d[0]
                c[1] += d[1]
        # Observed client traffic, without the probe itself. Interface RX is download.
        self._measured.append((last, now, {uid: (down * 8e-6 / dt, up * 8e-6 / dt)
                                           for uid, (up, down) in per_exit.items()}))
        for rates, src in ((self.exit_rate, per_exit), (self.client_rate, per_client)):
            for k in set(rates) | set(src):
                inst = src.get(k, (0, 0))
                old = rates.get(k, [0.0, 0.0])
                new = [old[i] + a * (inst[i] / dt - old[i]) for i in (0, 1)]
                if k not in src and max(new) < 100:
                    rates.pop(k, None)        # затихло — забываем
                else:
                    rates[k] = new

    def measured_mbps(self, uid, at):
        # A probe may return after one or more accounting ticks (UDP/ICMP timeouts).
        for start, end, rates in reversed(self._measured):
            if start < at <= end:
                return rates.get(uid, (0, 0))
        return (0, 0)

    def feed_clients(self, deltas: dict[tuple[str, str], list[int]], now: float) -> None:
        """Только скорости клиентов (балансировка в правиле, 1.24.0): {(выход, клиент): прирост байт трафика правила}.
        Скорости выходов у такой балансировки — общие с основной (весь трафик выхода): exit_rate ставит движок."""
        last, self._last = self._last, now
        if last is None or not 0 < now - last <= MAX_GAP:
            return
        dt = now - last
        a = 1 - math.exp(-dt / TAU)
        src = {(pk, out): d for (out, pk), d in deltas.items() if out and pk}
        for k in set(self.client_rate) | set(src):
            inst = src.get(k, (0, 0))
            old = self.client_rate.get(k, [0.0, 0.0])
            new = [old[i] + a * (inst[i] / dt - old[i]) for i in (0, 1)]
            if k not in src and max(new) < 100:
                self.client_rate.pop(k, None)
            else:
                self.client_rate[k] = new

    def rate(self, out: str) -> list[float]:
        return list(self.exit_rate.get(out, [0.0, 0.0]))

    # ------------------------------------------------------------ загрузка
    @staticmethod
    def capacities(members: list[dict]) -> dict[str, tuple[float, float]]:
        """{id: (мощность отдачи, мощность загрузки)} в байт/с, см. описание модуля."""
        out = {}
        tops = []
        for i in ("up", "down"):
            vals = [m[i] for m in members if m.get(i)]
            tops.append(max(vals) if vals else NOMINAL)
        for m in members:
            out[m["id"]] = (_bps(m.get("up") or tops[0]), _bps(m.get("down") or tops[1]))
        return out

    @staticmethod
    def _load(r, cap) -> float:
        return max(r[0] / cap[0], r[1] / cap[1])

    def loads(self, members: list[dict]) -> dict[str, float]:
        caps = self.capacities(members)
        return {i: self._load(self.rate(i), c) for i, c in caps.items()}

    # ------------------------------------------------------------ назначение
    def pick(self, members: list[dict], loads: dict[str, float] | None = None) -> str | None:
        """Самый свободный выход для нового клиента."""
        if not members:
            return None
        caps = self.capacities(members)
        loads = loads if loads is not None else self.loads(members)
        ids = [m["id"] for m in members]
        active = {i: 0 for i in ids}
        total = {i: 0 for i in ids}
        for pk, uid in self.assign.items():
            if uid in total:
                total[uid] += 1
                if max(self.client_rate.get((pk, uid), (0, 0))) >= ACTIVE_BPS:
                    active[uid] += 1
        w = {i: caps[i][1] for i in ids}
        return min(members, key=lambda m: (QUALITY_RANK[m.get("quality", "stable")],
                   round(loads[m["id"]] / QUANT), active[m["id"]] / w[m["id"]], total[m["id"]] / w[m["id"]]))["id"]

    def plan(self, members: list[dict], clients: list[str], now: float, *, hold: bool = False,
             manual: dict[str, str] | None = None) -> dict[str, str]:
        """members — [{"id", "up", "down"}] рабочих выходов балансировки (ограничения в Мбит/с или
        None) в порядке списка; clients — ключи клиентов «как у всех». → {клиент: id выхода}."""
        by_id = {m["id"]: m for m in members}
        ids = set(by_id)
        keep = set(clients)
        self.assign = {pk: u for pk, u in self.assign.items() if pk in keep}
        self.moved = {pk: t for pk, t in self.moved.items() if pk in keep}
        if not members:
            self.assign = {}
            self._imb_since = None
            return {}
        loads = self.loads(members)
        caps = self.capacities(members)
        proj = {i: self.rate(i) for i in ids}             # скорости выходов с учётом уже назначенных
        per_exit = self.counts()
        typical = self._typical()
        tested = [m for m in members if m.get("quality", "stable") in USABLE_QUALITY]
        requests = manual or {}
        self.manual = {pk for pk in self.manual if pk in self.assign and now - self.moved[pk] < CLIENT_PAUSE}
        for pk in sorted(clients):
            current = by_id.get(self.assign.get(pk))
            requested = by_id.get(requests.get(pk))
            if requested and not manual_eligible(requested, pk):
                requested = None
            if requested:
                self.manual.add(pk)
                self.moved[pk] = now
            elif pk in self.manual:
                if current and manual_eligible(current, pk):
                    continue
                self.manual.discard(pk)
            if requested is not None and requested is current:
                continue
            rank = QUALITY_RANK[current.get("quality", "stable")] if current else 0
            better = [m for m in tested if QUALITY_RANK[m.get("quality", "stable")] < rank and eligible(m, pk)] \
                if not hold and rank >= QUALITY_RANK["slow"] else []
            if better and rank == QUALITY_RANK["slow"] and eligible(current, pk):
                demand = self._estimate(pk, current["id"], per_exit, typical)
                better = [m for m in better if improves_delay(
                    current, m, [a + b for a, b in zip(proj[m["id"]], demand)],
                    current.get("load_threshold", GROUP_DEFAULTS["group_load"] / 100))]
            if requested or current is None or not eligible(current, pk) or better:
                prev = self.assign.pop(pk, None)
                uid = requested["id"] if requested else self.pick(better or [m for m in members if eligible(m, pk)], loads)
                if uid is None:
                    continue
                self.assign[pk] = uid
                if requested or prev is not None:
                    self.moved[pk] = now
                # Нагрузка выхода растёт с каждым назначенным клиентом. Без этого все клиенты упавшего
                # выхода уходили на один и тот же самый свободный выход (нагрузки считались один раз).
                est = self._estimate(pk, prev, per_exit, typical)
                proj[uid] = [proj[uid][0] + est[0], proj[uid][1] + est[1]]
                loads[uid] = self._load(proj[uid], caps[uid])
        if hold:
            self._imb_since = None
        else:
            self._rebalance(members, loads, now, proj)
        return dict(self.assign)

    def _typical(self) -> list[float]:
        """Средняя скорость активного клиента — оценка для клиента, о котором ничего не известно."""
        act = [r for r in self.client_rate.values() if max(r) >= ACTIVE_BPS]
        if not act:
            return [0.0, 0.0]
        return [sum(r[0] for r in act) / len(act), sum(r[1] for r in act) / len(act)]

    def _estimate(self, pk: str, prev: str | None, per_exit: dict[str, int], typical: list[float]) -> list[float]:
        """Сколько клиент добавит выходу: его недавняя скорость (через любой выход), иначе доля скорости
        прежнего выхода на одного его клиента (клиент упавшего выхода), иначе средний активный клиент."""
        own = [r for (p, _), r in self.client_rate.items() if p == pk]
        if own:
            return list(max(own, key=max))
        if prev is not None and per_exit.get(prev):
            r = self.rate(prev)
            return [r[0] / per_exit[prev], r[1] / per_exit[prev]]
        return list(typical)

    def _rebalance(self, members: list[dict], loads: dict[str, float], now: float, projected) -> None:
        if len(members) < 2:
            self._imb_since = None
            return
        caps = self.capacities(members)
        quality = {m["id"]: QUALITY_RANK[m.get("quality", "stable")] for m in members}
        hi = max(loads, key=loads.get)
        source = next(m for m in members if m["id"] == hi)
        if max(self.rate(hi)) < BUSY_BPS:
            self._imb_since = None
            return
        best = None
        for pk, uid in self.assign.items():
            if uid != hi or now - self.moved.get(pk, -1e18) < CLIENT_PAUSE:
                continue
            r = self.client_rate.get((pk, hi))
            if not r or max(r) < ACTIVE_BPS:
                continue
            h = self.rate(hi)
            new_hi = self._load([max(h[0] - r[0], 0), max(h[1] - r[1], 0)], caps[hi])
            for m in members:
                lo = m["id"]
                if lo == hi or quality[lo] > quality[hi] or not eligible(m, pk):
                    continue
                low = projected[lo]
                rates = [low[0] + r[0], low[1] + r[1]]
                if not improves_delay(source, m, rates, source.get("load_threshold", GROUP_DEFAULTS["group_load"] / 100)):
                    continue
                new_max = max(new_hi, self._load(rates, caps[lo]))
                if new_max <= GAIN * loads[hi] and (best is None or new_max < best[0]):
                    best = (new_max, pk, lo)
        if not best:
            self._imb_since = None
            return
        if self._imb_since is None:
            self._imb_since = now
        if now - self._imb_since < SUSTAIN or now - self._last_move < STEP:
            return
        _, pk, lo = best
        self.assign[pk] = lo
        self.moved[pk] = self._last_move = now
        self._imb_since = None
        self.last_move = {"pk": pk, "from": hi, "to": lo, "at": now}

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for uid in self.assign.values():
            out[uid] = out.get(uid, 0) + 1
        return out


class GroupBalancer:
    """Назначает клиентам выходы общего пула, сохраняя приоритет собственной группы."""

    def __init__(self):
        self.assign: dict[str, str] = {}
        self.overloaded: dict[str, float] = {}
        self.moved: dict[str, float] = {}
        self.manual: set[str] = set()
        self.last_move = -math.inf
        self.decisions: dict[str, dict] = {}

    def plan(self, members: list[dict], owners: dict[str, str | None], stats: Balancer,
             threshold: float, now: float, *, all_owners: dict | None = None,
             hold: bool = False, manual: dict[str, str] | None = None) -> dict[str, str]:
        all_owners = owners if all_owners is None else all_owners
        by_id = {m["id"]: m for m in members}
        requested = {pk: uid for pk, uid in (manual or {}).items()
                     if pk in owners and uid in by_id and manual_eligible(by_id[uid], pk)}
        self.manual = {pk for pk in self.manual if pk in owners and now - self.moved[pk] < CLIENT_PAUSE}
        self.decisions = {}
        stable = [m["id"] for m in members if m["quality"] == "stable"]
        slow_exits = [m["id"] for m in members if m["quality"] == "slow"]
        own: dict[str | None, list[str]] = {}
        shared: dict[str, list[str]] = {}
        standby = {m["id"] for m in members if m.get("preference") == "standby"}
        for uid in stable:
            own.setdefault(by_id[uid]["owner"], []).append(uid)
            for group in by_id[uid].get("shared_groups", ()):
                shared.setdefault(group, []).append(uid)

        def pool_only(uid, group):
            member = by_id[uid]
            return member["owner"] != group and group not in member.get("shared_groups", ())
        caps = stats.capacities(members)
        rates = {uid: stats.rate(uid) for uid in by_id}
        loads = {uid: stats._load(r, caps[uid]) for uid, r in rates.items()}
        recent: dict[str, list[float]] = {}
        active_on: dict[str, set[str]] = {}
        for (pk, uid), rate in stats.client_rate.items():
            if max(rate) >= ACTIVE_BPS:
                active_on.setdefault(uid, set()).add(pk)
            if pk in owners and max(rate) > max(recent.get(pk, (0, 0))):
                recent[pk] = rate

        def solo_at_capacity(pk, uid):
            return (by_id[uid]["quality"] != "lossy" and by_id[uid]["owner"] == owners[pk] and active_on.get(uid) == {pk}
                    and loads[uid] >= SOLO_CAPACITY)

        self.overloaded = {} if hold else {
            uid: self.overloaded.get(uid, now) for uid, load in loads.items() if load >= threshold}
        previous = self.assign
        def keep_current(pk, uid):
            candidate = by_id.get(uid)
            if pk not in owners or not candidate or not eligible(candidate, pk):
                return False
            if pk in requested:
                return requested[pk] == uid
            if pk in self.manual and manual_eligible(candidate, pk):
                return True
            if hold or candidate["quality"] == "stable" or solo_at_capacity(pk, uid):
                return True
            alternatives = stable + slow_exits if candidate["quality"] == "lossy" else stable
            return not any(eligible(by_id[i], pk) for i in alternatives)

        self.assign = {pk: uid for pk, uid in previous.items() if keep_current(pk, uid)}
        self.manual.intersection_update(self.assign)
        self.moved = {pk: at for pk, at in self.moved.items() if pk in owners}
        counts = stats.counts()
        local_counts: dict[str, int] = {}
        for pk, uid in self.assign.items():
            counts[uid] = counts.get(uid, 0) + 1
            if by_id[uid]["owner"] == owners[pk]:
                local_counts[uid] = local_counts.get(uid, 0) + 1
        def projected_rates(pk, uid):
            r = recent.get(pk, (0, 0))
            base = rates[uid]
            return base[0] + r[0], base[1] + r[1]

        def projected(pk, uid):
            return stats._load(projected_rates(pk, uid), caps[uid])

        def weight(uid):
            return min(caps[uid]) * (2 if by_id[uid].get("preference") == "preferred" else 1)

        def best(ids, owner):
            def score(uid):
                share = (local_counts.get(uid, 0) / weight(uid) if by_id[uid]["owner"] == owner
                         else counts.get(uid, 0) / min(caps[uid]))
                return (round(loads[uid] / QUANT), round(by_id[uid]["quota_used"], 1),
                        by_id[uid]["owner"] == owner and uid in standby, share)
            return min(ids, key=score)

        def place(pk, uid, reason, **detail):
            src = self.assign.get(pk) or previous.get(pk)
            self.decisions[pk] = {"from": src, "to": uid, "reason": reason, "threshold_pct": round(threshold * 100, 1),
                                  "source_load_pct": round(loads[src] * 100, 1) if src in loads else None,
                                  "destination_load_pct": round(loads[uid] * 100, 1),
                                  "destination_projected_pct": round(projected(pk, uid) * 100, 1), **detail}
            self.assign[pk] = uid
            counts[uid] = counts.get(uid, 0) + 1
            if by_id[uid]["owner"] == owners[pk]:
                local_counts[uid] = local_counts.get(uid, 0) + 1
            loads[uid] = projected(pk, uid)
            r = recent.get(pk, (0, 0))
            rates[uid] = [rates[uid][0] + r[0], rates[uid][1] + r[1]]

        for pk, owner in sorted(owners.items()):
            if pk in requested:
                if pk not in self.assign:
                    place(pk, requested[pk], "manual_move")
                self.manual.add(pk)
                self.moved[pk] = now
                continue
            if pk in self.assign:
                continue
            local = [uid for uid in own.get(owner, []) if eligible(by_id[uid], pk)]
            stable_allowed = [uid for uid in stable if eligible(by_id[uid], pk)]
            local_spare = [uid for uid in local if projected(pk, uid) < threshold]
            regular_spare = [uid for uid in local_spare if uid not in standby]
            granted = [uid for uid in shared.get(owner, ()) if eligible(by_id[uid], pk)]
            granted_spare = [uid for uid in granted if projected(pk, uid) < threshold]
            pool_spare = [uid for uid in stable_allowed if projected(pk, uid) < threshold]
            allowed = [uid for uid in by_id if eligible(by_id[uid], pk)]
            slow = [uid for uid in allowed if by_id[uid]["quality"] == "slow"]
            foreign_slow = [uid for uid in slow if by_id[uid]["owner"] != owner]
            src = previous.get(pk)
            reason = ("initial" if src is None else "unavailable" if src not in by_id else
                      "access_changed" if not eligible(by_id[src], pk) else
                      "packet_loss" if by_id[src]["quality"] == "lossy" else "high_latency")
            saturated_by_peer = [uid for uid in allowed if solo_at_capacity(pk, uid)]
            tiers = (("own", regular_spare or local_spare or saturated_by_peer), ("shared", granted_spare),
                     ("pool_spare", pool_spare), ("own_busy", local), ("shared_busy", granted),
                     ("stable", stable_allowed), ("slow_pool", foreign_slow),
                     ("allowed", slow or allowed))
            if reason == "high_latency":
                viable = {uid for uid in stable_allowed
                          if improves_delay(by_id[src], by_id[uid], projected_rates(pk, uid), threshold)}
                if not viable:
                    self.assign[pk] = src
                    counts[src] = counts.get(src, 0) + 1
                    if by_id[src]["owner"] == owner:
                        local_counts[src] = local_counts.get(src, 0) + 1
                    continue
                tiers = [(name, [uid for uid in choices if uid in viable]) for name, choices in tiers]
            for selection, choices in tiers:
                if choices:
                    place(pk, best(choices, owner), reason, selection=selection, candidates=len(choices),
                          own_candidates=len(local), own_with_headroom=len(local_spare))
                    if reason == "high_latency" and max(recent.get(pk, (0, 0))) >= ACTIVE_BPS:
                        self.moved[pk] = now
                    break
            else:
                if src is not None:
                    self.decisions[pk] = {"from": src, "to": None, "reason": reason,
                                          "selection": "no_route", "candidates": 0}

        if not hold and now - self.last_move >= STEP:
            congested_moves = []
            regular_move = None

            def move_order(item):
                pk, src = item
                return not pool_only(src, owners[pk]), -max(stats.client_rate.get((pk, src), (0, 0)))

            for pk, src in sorted(self.assign.items(), key=move_order):
                if now - self.moved.get(pk, -math.inf) < CLIENT_PAUSE:
                    continue
                owner = owners[pk]
                local = [uid for uid in own.get(owner, []) if uid != src and eligible(by_id[uid], pk)
                         and projected(pk, uid) < threshold]
                regular = [uid for uid in local if uid not in standby]
                granted = [uid for uid in shared.get(owner, ()) if uid != src and eligible(by_id[uid], pk)
                           and projected(pk, uid) < threshold]
                source_rate = stats.client_rate.get((pk, src), (0, 0))
                active = active_on.get(src, set())
                sustained = now - self.overloaded.get(src, math.inf)
                congested = sustained >= SUSTAIN and pk in active and len(active) > 1
                borrowed = by_id[src]["owner"] != owner
                if congested:
                    remaining = stats._load([max(rates[src][i] - source_rate[i], 0) for i in range(2)], caps[src])
                    fuller_access = borrowed or sum(not pool_only(src, all_owners.get(peer)) for peer in active) > 1
                    viable = [uid for uid in stable if uid != src and eligible(by_id[uid], pk)
                              and (fuller_access or by_id[uid]["owner"] == owner)
                              and projected(pk, uid) < threshold
                              and improves_delay(by_id[src], by_id[uid], projected_rates(pk, uid), threshold)
                              and max(remaining, projected(pk, uid)) <= GAIN * loads[src]]
                    if not viable:
                        continue
                    tiers = (regular, local, granted, viable)
                    destinations = next(choices for tier in tiers if (choices := [uid for uid in tier if uid in viable]))
                    uid = min(destinations, key=lambda uid: projected(pk, uid))
                    relief = loads[src] - max(remaining, projected(pk, uid))
                    detail = {"sustained_seconds": round(sustained), "active_on_source": len(active),
                              "source_projected_pct": round(remaining * 100, 1), "candidates": len(destinations)}
                    # Move pool traffic first. Among clients with the same access priority,
                    # pick the move that does the most to relieve the bottleneck.
                    congested_moves.append(((not pool_only(src, owner), -relief), pk, uid, detail))
                    continue
                # A normal return to an owned route must not override a declined latency move.
                if regular_move is not None or by_id[src]["quality"] == "slow":
                    continue
                if borrowed or src in standby:
                    returns = local if borrowed else regular
                    spare = [uid for uid in returns if projected(pk, uid) < threshold - QUANT]
                    destinations = [uid for uid in spare if uid not in standby] or spare
                    reason = "return_own" if borrowed else "leave_standby"
                    if not destinations and pool_only(src, owner):
                        destinations = [uid for uid in granted if projected(pk, uid) < threshold - QUANT]
                        reason = "return_shared"
                else:
                    destinations = []
                if not destinations and not borrowed and src not in standby and max(recent.get(pk, (0, 0))) < ACTIVE_BPS:
                    destinations = [uid for uid in regular if (local_counts.get(uid, 0) + 1) / weight(uid)
                                    < local_counts[src] / weight(src) and loads[uid] <= loads[src] + QUANT]
                    reason = "spread_idle"
                if destinations:
                    regular_move = pk, best(destinations, owner), reason, {"candidates": len(destinations)}
            if congested_moves:
                _, pk, uid, detail = min(congested_moves, key=lambda move: move[0])
                regular_move = pk, uid, "sustained_load", detail
            if regular_move:
                pk, uid, reason, detail = regular_move
                place(pk, uid, reason, **detail)
                self.last_move = self.moved[pk] = now
        return dict(self.assign)

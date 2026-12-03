"""Льготный период групп без доступного собственного выхода."""
from __future__ import annotations

import time

from .store import Store
from .traffic import month_key

DAY = 86400
REMOVAL_GRACE = 2 * 3600
STARTUP_GRACE = 120
DEFAULT_DAYS = 7
MAX_DAYS = 365
AUTO_OFF = "group_exit"


def exempt(st: dict, owner: str | None) -> bool:
    return st.get("panel_accounts", {}).get(owner, {}).get("allow_no_exit") is True


def days(st: dict) -> int:
    value = st["settings"].get("group_exit_days")
    return value if type(value) is int and 1 <= value <= MAX_DAYS else DEFAULT_DAYS


def can_create(engine, st: dict, owner: str, *, excluding: str | None = None) -> bool:
    # Excluding an exit from automatic balancing does not prevent clients from pinning to it.
    return Store.can_add_client(st, owner, lambda u: u["id"] != excluding and engine._group_exit_available(st, u, ()))


def warning(st: dict, owner: str | None, now: float, *, include_revoked_grace: bool = False) -> dict | None:
    outage = st.get("group_exit_outages", {}).get(owner)
    if not outage or exempt(st, owner):
        return None
    early = now < outage["warn_at"]
    if early and not (include_revoked_grace and outage["reason"] == "revoked"):
        return None
    deadline = outage["warn_at"] + days(st) * DAY
    return {"deadline": deadline, "reason": outage["reason"], "suspended": now >= deadline,
            **({"early": True} if early else {})}


def suspended(st: dict, owner: str | None, now: float) -> bool:
    status = warning(st, owner, now)
    return bool(status and status["suspended"])


def warnings(st: dict, now: float) -> list[dict]:
    rows = [{"username": owner, **row} for owner in st.get("group_exit_outages", {})
            if owner in st.get("panel_accounts", {}) and (row := warning(st, owner, now))]
    return sorted(rows, key=lambda row: (row["deadline"], row["username"]))


def removed(engine, st: dict, owner: str, now: float, *, reason: str = "removed") -> None:
    if owner not in st.get("panel_accounts", {}) or owner not in st.get("client_owners", {}).values() \
            or can_create(engine, st, owner):
        return
    outages = st.setdefault("group_exit_outages", {})
    warn_at = int(now) + REMOVAL_GRACE
    if owner not in outages or warn_at < outages[owner]["warn_at"]:
        outages[owner] = {"warn_at": warn_at, "reason": reason}


def _client_limit(engine, pk: str, limit: dict, now: float) -> dict:
    # Сохраняем действие ручного включения после уже обработанного срока или лимита.
    expires = limit.get("expires")
    if expires and now >= expires:
        return {"auto_off": "exp", "exp_done": expires} if limit.get("exp_done") != expires else {}
    period = limit.get("period") or "month"
    key = month_key(now) if period == "month" else "total"
    quota = limit.get("quota")
    if quota and limit.get("quota_done") != key and engine.traffic.used(pk, period) >= quota:
        return {"auto_off": "quota:" + key, "quota_done": key}
    return {}


def reconcile(engine, now: float | None = None) -> None:
    """Вызывается под блокировкой движка после получения состояния клиентов и выходов."""
    now = time.time() if now is None else now
    st = engine.store.peek(lambda state: dict(state))
    accounts = st.get("panel_accounts", {})
    limits = st.get("limits", {})
    if not accounts and not any(limit.get("auto_off") == AUTO_OFF for limit in limits.values()):
        return
    owners = st.get("client_owners", {})
    groups = {owners.get(client["public_key"]) for client in engine.clients} & accounts.keys()
    restored = {owner for owner in groups if exempt(st, owner)}
    configured, enabled, checking = set(), set(), set()
    for u in st["upstreams"]:
        related = groups & Store.full_exit_groups(u)
        configured.update(related)
        if not related or not u.get("enabled", True):
            continue
        enabled.update(related)
        if u.get("verified") and engine._group_exit_available(st, u, ()):
            restored.update(related)
            continue
        h = engine.health.get(u["id"], {})
        awaiting_probe = h.get("group_quality") == "checking"
        # Подтверждённый ранее выход с нормальным рукопожатием может ждать свободный слот проверки
        # дольше прогрева движка. Пока нет результата, приостанавливать группу нельзя.
        if (awaiting_probe and u.get("verified") and h.get("healthy")) or (
                now < engine.group_access_ready_at and (not h or h.get("state") == "connecting" or awaiting_probe)):
            checking.update(related)

    old = st.get("group_exit_outages", {})
    outages = {owner: old[owner] for owner in groups - restored if owner in old}
    for owner in groups - restored - checking:
        reason = "unavailable" if owner in enabled else "disabled" if owner in configured else "missing"
        outages.setdefault(owner, {"warn_at": int(now) + DAY, "reason": reason})
    st["group_exit_outages"] = outages
    blocked = {owner for owner in outages if owner not in checking and suspended(st, owner, now)}
    wanted, marks, clear = {}, {}, set()
    for client in engine.clients:
        pk = client["public_key"]
        owner = owners.get(pk)
        limit = limits.get(pk, {})
        held = limit.get("auto_off") == AUTO_OFF
        if client["enabled"] and owner in blocked:
            marks[pk] = {"auto_off": AUTO_OFF}
            wanted[pk] = False
        elif held and (owner in restored or owner not in accounts):
            reason = {} if client["enabled"] else _client_limit(engine, pk, limit, now)
            if reason:
                marks[pk] = reason
            elif client["enabled"]:
                clear.add(pk)
            else:
                wanted[pk] = True

    def save(state):
        if outages:
            state["group_exit_outages"] = outages
        else:
            state.pop("group_exit_outages", None)
        limits = state.setdefault("limits", {})
        for pk, fields in marks.items():
            limits.setdefault(pk, {}).update(fields)
        for pk in clear:
            if (limit := limits.get(pk)) and limit.get("auto_off") == AUTO_OFF:
                limit.pop("auto_off")
                if not limit:
                    limits.pop(pk)

    # Намерение уже на диске к моменту отключения VPN. Если syncconf или процесс упадёт,
    # следующий проход повторит операцию и сможет включить только помеченных клиентов.
    if old != outages or clear or any(limits.get(pk, {}).get("auto_off") != fields["auto_off"]
                                     for pk, fields in marks.items()):
        engine.store.mutate(save)
    if wanted:
        done = engine.srv.set_enabled_many(wanted)
        clear = {pk for pk in done if wanted[pk]}
        if clear:
            marks = {}
            engine.store.mutate(save)

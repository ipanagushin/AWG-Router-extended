"""Состояние для браузера (/api/state, опрашивается каждые несколько секунд), общие настройки,
«Применить заново» и отладка."""
from __future__ import annotations

import hashlib
import json
import re
import time

from .. import (awgconf, balance, checks, config, countries, group_access, hostnet, limits, lists, notify,
                selfupdate, tggroups, totp)
from ..exit_availability import KEEP as AVAILABILITY_KEEP, PERIODS as AVAILABILITY_PERIODS, transport_observation
from ..i18n import Msg
from ..panel import (app, engine, notifier, panel_access, panel_origin, panel_url, store, tls, updates)
from ..probe import TARGETS as PROBE_TARGETS
from ..store import Store
from ..traffic import SPEED_LONG_WINDOW, SPEED_WINDOW, month_key, speed_period_keys
from ..updates import installed_release
from . import auth, clients, routing, server, telegram
from .exits import exit_sharing_view
from ..engine.common import KERNEL_MIN
from ..engine.node_health import EVERY as NODE_CHECK_INTERVAL
from ..engine.node_health import MAX_AGE as NODE_SAMPLE_MAX_AGE

# -------------------------------------------------------------------- state
def _upstream_view(st: dict, u: dict, bal_members: set | None = None, bal_counts: dict | None = None) -> dict:
    if bal_members is None:
        bal_members = {m["id"] for m in engine.balance_members(st)}
    if bal_counts is None:
        bal_counts = engine.balancer.counts()
    try:
        pc = engine.parsed(u)
        info = {"endpoint": pc.endpoint, "address": pc.address, "mtu": pc.mtu,
                "version": pc.version, "kind": pc.kind, "own_list": u.get("own_list"),
                "socks_user": pc.socks.get("user") if pc.kind == "socks5" else None,
                "quic": bool(u.get("quic")) if pc.kind == "socks5" else True,
                "config_error": None}
    except awgconf.ConfigError as e:
        info = {"config_error": str(e)}
    eff = engine.resolve("up:" + u["id"], st)
    return {"id": u["id"], "name": u["name"], "num": u["num"],
            "owner": u.get("owner"), "verified": bool(u.get("verified")),
            "group_preference": u.get("group_preference", "normal"),
            "iface": f"{config.IFACE_PREFIX}{u['num']}", "enabled": u.get("enabled", True),
            "fallback": u.get("fallback", "direct"), "created": u.get("created"),
            **info, "health": engine.health.get(u["id"], {"state": "down"}), "effective": eff,
            "refs": Store.outbound_refs(st, "up:" + u["id"]),
            "quota": u.get("quota"), "quota_action": engine.quota_target(u) or "notify",
            "over_quota": bool(u.get("quota")) and engine.traffic.out_used(u["id"]) >= u["quota"],
            "traffic": engine.traffic.out_view(u["id"]),
            "rate_down": u.get("rate_down"), "rate_up": u.get("rate_up"),
            # сейчас, байт/с: [от клиентов, к клиентам]
            "speed": [round(x) for x in engine.balancer.rate(u["id"])],
            "balance": u["id"] in bal_members, "bal_clients": bal_counts.get(u["id"], 0)}


def _counts(plan: dict) -> dict[str, int]:
    out: dict[str, int] = {}
    for uid in plan.values():
        out[uid] = out.get(uid, 0) + 1
    return out


def _pool_exit_status(st: dict, u: dict, skip) -> str:
    health = engine.health.get(u["id"], {})
    quality = health.get("group_quality")
    if engine._group_exit_available(st, u, skip):
        return quality if quality in ("slow", "lossy") else "available"
    if u.get("enabled", True) and quality != "unreachable" and (
        quality == "checking" or health.get("state") == "connecting"
        or health.get("healthy") and u.get("owner") and not u.get("verified")
    ):
        return "checking"
    return "unavailable"


def _pool_visible(u: dict, account: str, keys: set, skip: set) -> bool:
    access = u.get("pool_access")
    return u["id"] not in skip and (not access or access["scope"] == "owner" and account in Store.full_exit_groups(u)
                                    or bool(keys.intersection(access["clients"])))


def _exit_scope(u: dict, account: str) -> str:
    if u.get("owner") == account:
        return "own"
    if account in Store.full_exit_groups(u):
        return "shared"
    return "key" if u.get("pool_access") else "pool"


def _active_exit_clients() -> dict[str, set[str]]:
    active_by_exit: dict[str, set[str]] = {}
    if engine.acct_state == "ok":
        for pk, uids in engine.recent_client_exits.items():
            for uid in uids:
                active_by_exit.setdefault(uid, set()).add(pk)
    return active_by_exit


def _visible_group_exits(st: dict, account: str, *,
                         active_by_exit: dict[str, set[str]] | None = None) -> tuple[list[dict], int | None]:
    """Ограниченные сведения о выходах, доступных группе или отдельным клиентам."""
    keys = {pk for pk, owner in st.get("client_owners", {}).items() if owner == account}
    skip = set((st["routing"].get("balance") or {}).get("skip") or [])
    accounting = engine.acct_state == "ok"
    if active_by_exit is None:
        active_by_exit = _active_exit_clients()
    active_in_pool = set()
    rows = []
    for u in st["upstreams"]:
        uid = u["id"]
        if not _pool_visible(u, account, keys, skip):
            continue
        health = engine.health.get(uid, {})
        status = _pool_exit_status(st, u, skip)
        quota = u.get("quota")
        active = active_by_exit.get(uid, set())
        scope = _exit_scope(u, account)
        if scope == "pool":
            active_in_pool.update(active)
        rows.append({"name": u["name"], "scope": scope,
                     "status": status, "rate_down": u.get("rate_down"),
                     "rate_up": u.get("rate_up"), "quota": quota,
                     "latency_ms": health.get("group_latency_ms") if u.get("enabled", True) else None,
                     "active_clients": len(active) if accounting else None,
                     "remaining": max(0, quota - engine.traffic.out_used(uid)) if accounting and quota else None,
                     "speed": [round(x) for x in engine.balancer.rate(uid)]
                     if accounting and status in ("available", "slow", "lossy") else None,
                     **({"condition": health["condition"]} if status == "available" and health.get("condition") else {})})
    return rows, len(active_in_pool) if accounting else None


def _quality_exits(st: dict, account: str | None) -> list[dict]:
    if account is None:
        return st["upstreams"]
    return sorted((u for u in st["upstreams"] if account in Store.full_exit_groups(u)),
                  key=lambda u: u.get("owner") != account)


def _quality_scope(u: dict, account: str | None) -> str:
    if account is not None:
        return _exit_scope(u, account)
    return "own" if u.get("owner") is None else "pool"


def _quality_row(u: dict, account: str | None) -> dict:
    uid = u["id"]
    health = engine.health.get(uid, {})
    target = engine.target
    if not u.get("enabled", True):
        status = "disabled"
    elif target is None or not target.exists:
        status = "monitor_unavailable"
    elif health.get("state") in ("down", "error", "stale"):
        status = "transport_down"
    elif health.get("group_probe_stale"):
        status = "checking"
    else:
        status = health.get("group_quality") or "checking"
    measured = status not in ("disabled", "monitor_unavailable")
    at, load = getattr(engine.rt.get(uid), "probe_load", (None, None))
    current = measured and at is not None and (health.get("path_probe") or {}).get("at") == at
    return {"id": uid, "name": u["name"], "scope": _quality_scope(u, account), "status": status,
            "probe": health.get("path_probe") if measured else None,
            **({"condition": health["condition"]} if status == "stable" and health.get("condition") else {}),
            **({"load": load} if account is None and current and load else {}),
            "icmp_probe": health.get("icmp_probe") if measured else None,
            "transport": transport_observation(health) if measured else None,
            "udp_enabled": health.get("kind") != "socks5" or bool(u.get("quic")),
            "probe_running": measured and bool(getattr(engine.rt.get(uid), "group_probe_busy", False)),
            "issues": (health.get("probe_issues") or []) if measured else [],
            **({"owner": u.get("owner")} if account is None else {})}


def _node_view(target, phase: str | None, account: str | None) -> dict:
    if phase in ("starting", "server_restart", "engine"):
        service = "starting"
    elif phase == "server_down" or target is None or not target.exists:
        service = "down"
    else:
        service = "ok"
    sample = getattr(engine, "node_health", {})
    same_target = target is not None and sample.get("target_key") == target.key
    fresh = same_target and 0 <= time.time() - sample.get("at", 0) <= NODE_SAMPLE_MAX_AGE
    keys = ("status", "at", "tls", "latency_ms")
    return {"service": service, "check_interval": NODE_CHECK_INTERVAL, "tls_targets": PROBE_TARGETS,
            "hold": bool(same_target and sample.get("hold") and (fresh or service != "ok")),
            **({key: sample[key] for key in keys} if fresh else {"status": "checking"}),
            **({"max_latency_ms": sample.get("max_latency_ms")} if fresh else {}),
            **({"tls_ms": sample["tls_ms"]} if fresh and "tls_ms" in sample else {}),
            **({"repeated": True} if fresh and sample.get("repeated") else {}),
            **({"load": sample["load"]} if fresh and account is None and sample.get("load") else {}),
            **({"affected": sample.get("affected", 0)} if fresh and account is None else {})}


def _group_journal_row(event: dict, account: str, owners: dict, exits: dict, skipped: set) -> dict | None:
    pk = event.get("client")
    own_client = event.get("group") == account and owners.get(pk) == account
    own_exits = {side for side in ("from", "to") if event.get(side + "_owner") == account
                 and exits.get(event.get(side), {}).get("owner") == account}
    if not own_client and not own_exits:
        return None

    row = {key: event.get(key) for key in ("at", "reason", "status")}
    if own_client:
        row.update(client=pk, client_name=event.get("client_name"))
    for side in ("from", "to"):
        uid = event.get(side)
        row[side] = bool(uid)
        u = exits.get(uid)
        if side in own_exits:
            row[side + "_name"] = event.get(side + "_name") or u["name"]
            row[side + "_scope"] = "own"
        elif own_client and u and uid not in skipped and Store.pool_allows(u, pk, account):
            row[side + "_name"] = u["name"]
            row[side + "_scope"] = _exit_scope(u, account)
    if "from" in own_exits and event.get("source_load_pct") is not None:
        row.update(source_load_pct=event["source_load_pct"], threshold_pct=event.get("threshold_pct"))
    if "from" in own_exits and event.get("source_loss_pct") is not None:
        row["source_loss_pct"] = event["source_loss_pct"]
    return row


@app.get("/api/balance-history/{page}/{snapshot}", scope="session")
def balance_history(req, page, snapshot):
    account = auth.request_account(req)
    if account is not None:
        st = store.snapshot()
        exits = {u["id"]: u for u in st["upstreams"]}
        owners = st.get("client_owners", {})
        skipped = set((st["routing"].get("balance") or {}).get("skip") or [])

    def project(event):
        return event if account is None else _group_journal_row(event, account, owners, exits, skipped)

    return _history_page(engine.balance_journal, page, snapshot, project)


@app.get("/api/exit-history/{page}/{snapshot}", scope="session")
def exit_history(req, page, snapshot):
    account = auth.request_account(req)
    visible = {u["id"]: u for u in _quality_exits(store.snapshot(), account)} if account is not None else {}
    headers = getattr(req, "headers", {})
    selected = headers.get("X-AWGR-Exit")

    def project(event):
        if selected and event.get("exit") != selected:
            return None
        if account is None:
            return {k: v for k, v in event.items() if k != "audience"}
        u = visible.get(event.get("exit"))
        if u is None or event.get("owner") != u.get("owner"):
            return None
        return {**{k: event.get(k) for k in ("at", "signal", "status", "previous", "probe")},
                "name": u["name"], "scope": _quality_scope(u, account)}

    return _history_page(engine.exit_journal, page, snapshot, project)


def _availability_owner(req, uid, period):
    if period not in AVAILABILITY_PERIODS:
        checks.bad("err.bad_value")
    account = auth.request_account(req)
    u = Store.upstream(store.snapshot(), uid)
    if u is None or account is not None and account not in Store.full_exit_groups(u):
        checks.bad("err.not_found", 404)
    return u["owner"] if account is not None else None


@app.get("/api/exit-availability/{uid}/{period}", scope="session")
def exit_availability(req, uid, period):
    owner = _availability_owner(req, uid, period)
    result = engine.exit_availability.view(uid, owner, period, time.time())
    if auth.request_account(req) is not None:
        _hide_host_load(result["intervals"])
    return result


def _hide_host_load(entries):
    for entry in entries:
        for key in ("sample", "example"):
            if isinstance(entry.get(key), dict):
                entry[key].pop("load", None)


@app.get("/api/exit-availability/{uid}/{period}/{stamp}", scope="session")
def exit_availability_details(req, uid, period, stamp):
    owner = _availability_owner(req, uid, period)
    if not re.fullmatch(r"[0-9]{1,12}", stamp):
        checks.bad("err.bad_value")
    start, now = int(stamp), time.time()
    step = AVAILABILITY_PERIODS[period]
    if start % step or not now - AVAILABILITY_KEEP <= start <= now:
        checks.bad("err.bad_value")
    entries = engine.exit_availability.interval_details(uid, owner, start, step, now)
    if auth.request_account(req) is not None:
        _hide_host_load(entries)
    return entries


@app.get("/api/exit-availability-preview", scope="session")
def exit_availability_preview(req):
    account = auth.request_account(req)
    if account is None:
        return {}
    ids_by_owner: dict[str, list[str]] = {account: []}
    for u in _quality_exits(store.snapshot(), account):
        ids_by_owner.setdefault(u["owner"], []).append(u["id"])
    now = time.time()
    preview = engine.exit_availability.last_hour(ids_by_owner.pop(account), account, now)
    for owner, uids in ids_by_owner.items():
        preview["exits"].update(engine.exit_availability.last_hour(uids, owner, now)["exits"])
    return preview


def _history_page(journal, page, snapshot, project):
    if not re.fullmatch(r"[1-9][0-9]{0,5}", page) or not re.fullmatch(r"[0-9]{1,13}", snapshot):
        checks.bad("err.bad_value")
    page_number = int(page)
    now = int(time.time() * 1000)
    anchor = int(snapshot) or now
    days, per_page = 7, 10
    if not 0 <= now - anchor <= days * 86_400_000:
        checks.bad("err.bad_value")
    rows = journal.history(anchor / 1000, days, (page_number - 1) * per_page, per_page + 1, project)
    return {"rows": rows[:per_page], "more": len(rows) > per_page, "snapshot": anchor}


def _balance_overview(st: dict, account: str | None, local_day: int | None = None) -> dict:
    owners = st.get("client_owners", {})
    exits = {u["id"]: u for u in st["upstreams"]}
    skipped = set((st["routing"].get("balance") or {}).get("skip") or [])
    accounting = engine.acct_state == "ok"
    own_in_pool = set()
    pool_routes: dict[str, list[str]] = {}
    activity: dict[str, list[int]] = {}
    owned_exit_users: tuple[set[str], set[str]] = (set(), set())
    summary = engine.balance_journal.summary(account, since=local_day)
    guest_by_exit, recent = engine.balance_journal.exit_activity(account, since=local_day)
    if accounting:
        for pk, uids in engine.recent_client_exits.items():
            owner = owners.get(pk)
            for uid in set(uids):
                u = exits.get(uid)
                if not u:
                    continue
                guest = owner != u.get("owner")
                if guest and owner is not None and (account is None or owner == account) and uid not in skipped \
                        and Store.pool_allows(u, pk, owner):
                    own_in_pool.add(pk)
                    if account is not None:
                        pool_routes.setdefault(pk, []).append(u["name"])
                if account is None or u.get("owner") == account:
                    activity.setdefault(uid, [0, 0])[int(guest)] += 1
                    if account is not None and u.get("enabled", True):
                        owned_exit_users[guest].add(pk)
    rows = []
    for uid, u in exits.items():
        if account is not None and u.get("owner") != account:
            continue
        own, guests = activity.get(uid, [0, 0]) if accounting else (None, None)
        health = engine.health.get(uid, {})
        status = _pool_exit_status(st, u, ())
        rows.append({"name": u["name"], "owner": u.get("owner"), "own": own, "guests": guests, "status": status,
                     "guest_today": guest_by_exit.get(uid, 0),
                     "latency_ms": health.get("group_latency_ms") if u.get("enabled", True) else None,
                     "rate_down": u.get("rate_down"), "rate_up": u.get("rate_up"),
                     "speed": [round(x) for x in engine.balancer.rate(uid)]
                     if accounting and status in ("available", "slow", "lossy") else None})
    out = {"in_pool": len(own_in_pool) if accounting else None, "exits": rows, **summary}
    if account is not None:
        out["owned_exit_clients"] = {key: len(users) if accounting else None
                                     for key, users in zip(("own", "guests"), owned_exit_users)}
        out["recent"] = [row for event in engine.balance_journal.recent_for(account)
                         if (row := _group_journal_row(event, account, owners, exits, skipped)) is not None]
        names = {c["public_key"]: c.get("name") or c.get("ip") for c in engine.clients if owners.get(c["public_key"]) == account}
        active = sorted(((pk, routes) for pk, routes in pool_routes.items() if pk in names),
                        key=lambda item: (names[item[0]] or "").casefold())
        out["pool_clients"] = [{"key": pk, "name": names[pk], "routes": sorted(set(routes))}
                               for pk, routes in active[:8]]
        transitions = []
        for event in recent:
            pk = event["client"]
            if pk not in names:
                continue
            route_names = {}
            for side in ("from", "to"):
                uid = event[side]
                u = exits.get(uid)
                route_names[side] = event.get(side + "_name") if event.get(side + "_owner") == account else (
                    u["name"] if u and uid not in skipped and Store.pool_allows(u, pk, account) else None)
            transitions.append({"key": pk, "name": names[pk], "at": event["at"], "reason": event["reason"], **route_names})
            if len(transitions) == 4:
                break
        out["transitions"] = transitions
    return out

def _state_tag(out: dict) -> str:
    """Отпечаток состояния для опроса браузера: тот же отпечаток — вкладку перерисовывать незачем (тысяча
    клиентов — четверть секунды на компьютере и секунды на телефоне). Время, процессор и память меняются на
    каждом запросе и в отпечаток не входят — их браузер получает всегда."""
    def plain(v):
        return v.to_json() if isinstance(v, Msg) else str(v)
    return hashlib.sha256(json.dumps(out, default=plain).encode()).hexdigest()[:20]


def _period_start(headers, name: str, now: float, limit: int) -> int | None:
    value = headers.get(name, "") if headers else ""
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value):
        stamp = int(value)
        if stamp % 60 == 0 and 0 <= now - stamp < limit:
            return stamp
    return None


@app.get("/api/state", scope="session")
def get_state(req):
    """Состояние для браузера. Заголовок X-State-Tag с отпечатком прошлого ответа: ничего не изменилось —
    короткий ответ {"same": true} со временем, процессором, памятью и скоростью клиентов (без сжатия и разбора
    всего состояния)."""
    account = auth.request_account(req)
    headers = getattr(req, "headers", None)
    now = time.time()
    local_day = _period_start(headers, "X-AWGR-Day-Start", now, 26 * 3600)
    starts = {"speed_peak_day": local_day,
              "speed_peak_hour": _period_start(headers, "X-AWGR-Hour-Start", now, 3600),
              "speed_peak": _period_start(headers, "X-AWGR-Month-Start", now, 32 * 86400)}
    starts = {field: ts for field, ts in starts.items() if ts is not None}
    options = {"local_day": local_day, "peak_keys": speed_period_keys(now, starts)} if starts else {}
    out = _state_view(account, **options) if account or options else _state_view()
    last = out["engine"].pop("last_reconcile")
    out["tag"] = _state_tag(out)
    out["engine"]["last_reconcile"] = last
    vol = {"now": time.time(),
           # демо: постоянные числа — снимки README не меняются от загрузки машины, где их снимали
           "system": None if account else {"cpu": 7.0, "cores": 2, "load": [0.14, 0.11, 0.09], "mem": [770 * 2**20, 2 * 2**30]}
           if config.DRY_RUN else hostnet.system_view(),
           # скорость клиентов сейчас (список клиентов, 1.23.0): меняется на каждом замере — вне отпечатка
           # Браузер вне вкладки «Клиенты» может отказаться от дополнительного опроса AWG.
           "speeds": {} if headers and headers.get("X-Speeds") == "0" else engine.client_speeds()}
    speed_window = SPEED_LONG_WINDOW if headers and headers.get("X-Speed-Window") == "120" else SPEED_WINDOW
    vol["speed_chart"] = engine.traffic.speed_chart(account, vol["now"], speed_window)
    cutoff = vol["now"] - 180
    vol["client_online"] = sum(
        1 for c in engine.clients
        if c.get("enabled") and (stamp := (c.get("live") or {}).get("handshake")) and stamp > cutoff
    )
    if account and vol["speeds"]:
        own = {row["public_key"] for row in out["clients"]}
        vol["speeds"] = {pk: v for pk, v in vol["speeds"].items() if pk in own}
    seen = req.headers.get("X-State-Tag") if req is not None and getattr(req, "headers", None) else None
    if seen and seen == out["tag"]:
        return {"same": True, "tag": out["tag"], "last_reconcile": last, **vol}
    return {**out, **vol}


def _client_rows(st: dict, account: str | None, default_rates: dict | None = None,
                 *, bot_name: str | None = None, peak_keys: dict | None = None) -> list[dict]:
    # Адрес панели и ссылки — один раз на запрос: share_url() на каждого клиента заново копировал всё
    # состояние (panel_url → snapshot), и ответ на тысячу клиентов со ссылками занимал полторы секунды.
    origin = panel_origin()
    share_of: dict = {}
    for tok, sh in st.get("shares", {}).items():
        share_of.setdefault(sh.get("pk"), tok)
    ingress_ips = engine.srv.ingress_ips()
    own_exits = {u["id"] for u in st["upstreams"] if u.get("owner") == account} if account else set()
    exits_by_num = {u["num"]: u for u in st["upstreams"]}
    exits_by_id = {u["id"]: u for u in st["upstreams"]}
    recent = engine.recent_client_exits
    skipped = set((st["routing"].get("balance") or {}).get("skip") or [])
    rows = []
    for c in engine.clients:
        pk = c["public_key"]
        owner = st.get("client_owners", {}).get(pk)
        if account and owner != account:
            continue
        cp = st["clients"].get(pk, {})
        fixed = Store.fixed_exit(cp)
        choices = [u["id"] for u in st["upstreams"] if Store.can_pin_exit(u, pk, owner, account)]
        pol = engine.policy_for(st, pk)
        out = engine.default_out(st, pk, pol)
        effective = engine.resolve_client(out, st, pk)
        actual = exits_by_num.get(effective)
        host = (st.get("chost") or {}).get(pk)
        row = {
            **c,
            "owner": owner,
            "dns": st.get("client_dns", {}).get(pk, []),
            "traffic": engine.traffic.view(pk, history=False, peak_keys=peak_keys),
            "limits": limits.view(st.get("limits", {}).get(pk)),
            "share_url": f"{origin}/s/{share_of[c['public_key']]}" if c["public_key"] in share_of else None,
            "bot_url": f"https://t.me/{bot_name}?start={share_of[c['public_key']]}"
                       if bot_name and c["public_key"] in share_of else None,
            "cps": clients.cps_view(st.get("cps", {}).get(pk)),
            "host": host if host and ":" not in host and (not ingress_ips or host in ingress_ips) else None,
            "fixed_exit": fixed if not account or fixed in own_exits or fixed in choices else None,
            "fixed_exit_assigned": bool(fixed),
            "fixed_access_revoked": bool(cp.get("shared_fixed_exit") and not any(
                fixed == u["id"] and owner in Store.full_exit_groups(u) for u in st["upstreams"])),
            "fixed_fallback": cp.get("fixed_fallback", "block") if fixed else None,
            "manual_route": bool(fixed or cp.get("outbound", "inherit") != "inherit"),
            "balanced": bool(pol.get("group") or pol["balanced"]),
            "fixed_choices": choices,
        }
        if actual and (not account or actual["id"] in own_exits or
                       actual["id"] not in skipped and Store.pool_allows(actual, pk, owner)):
            issue = engine.health.get(actual["id"], {}).get("group_quality")
            if issue in ("slow", "lossy", "unreachable"):
                row["exit_issue"] = issue
        if owner and default_rates and owner in default_rates:
            row["default_rates"] = default_rates[owner]
        if account:
            shared = actual and actual["id"] not in own_exits and Store.pool_allows(actual, pk, owner)
            by_out = row["traffic"].get("by_out", {})
            exit_traffic = []
            for uid, (rx, tx) in by_out.items():
                if not (rx or tx):
                    continue
                totals = {"month_rx": rx, "month_tx": tx}
                if uid == "direct":
                    exit_traffic.append({"direct": True, **totals})
                elif u := exits_by_id.get(uid):
                    if uid in own_exits or (uid not in skipped and Store.pool_allows(u, pk, owner)):
                        exit_traffic.append({"name": u["name"], "scope": _exit_scope(u, account), **totals})
            active_exits = [{"name": u["name"], "scope": _exit_scope(u, account)}
                            for uid in set(recent.get(pk, ())) if (u := exits_by_id.get(uid))
                            and (uid in own_exits or uid not in skipped and Store.pool_allows(u, pk, owner))]
            active_exits.sort(key=lambda exit: (exit["name"], exit["scope"]))
            pool_traffic = sorted({exit["name"] for exit in active_exits if exit["scope"] == "pool"})
            if "by_out" in row["traffic"]:
                row["traffic"] = {**row["traffic"], "by_out": {uid: value for uid, value in by_out.items() if uid in own_exits}}
            row.update(policy={"outbound": "inherit", "rules_mode": "inherit", "rules": [], "note": cp.get("note", "")},
                       default=out if not out.startswith("up:") or out[3:] in own_exits else "block",
                       effective=effective if effective in ("direct", "block") or actual and actual["id"] in own_exits else "block",
                       shared_exit=bool(shared),
                       shared_exit_name=actual["name"] if shared and (
                           actual["id"] not in skipped or account in Store.full_exit_groups(actual)) else None,
                       shared_exit_id=actual["id"] if shared and account in Store.full_exit_groups(actual) else None,
                       shared_exit_scope=_exit_scope(actual, account) if shared else None,
                       shared_pool=bool(shared and pol.get("group") and _exit_scope(actual, account) == "pool"),
                       pool_traffic=pool_traffic,
                       active_exits=active_exits,
                       exit_traffic=sorted(exit_traffic, key=lambda x: -(x["month_rx"] + x["month_tx"])))
            rows.append(row)
            continue
        rows.append({**row,
            "policy": {"outbound": cp.get("outbound", "inherit"),
                       "rules_mode": cp.get("rules_mode", "inherit"),
                       "rules": cp.get("rules") or [], "note": cp.get("note", "")},
            "default": out,
            "active_exits": [{"name": u["name"]} for uid in recent.get(pk, ()) if (u := exits_by_id.get(uid))]
                            + ([{"name": None, "direct": True}] if "direct" in recent.get(pk, ()) else []),
            # трафик по своим правилам за месяц — только у клиентов со своими правилами (раздел «Правила клиентов»);
            # остальным окно клиента берёт его отдельным запросом (/api/rule-traffic/…): опрос не должен расти
            **({"rule_traffic": engine.traffic.client_rules(c["public_key"])}
               if cp.get("rules_mode") == "custom" else {}),
            "effective": effective,
        })
    rows.sort(key=lambda c: tuple(int(x) for x in (c.get("ip") or "255.255.255.255").split(".")))
    return rows


def _state_view(account: str | None = None, *, local_day: int | None = None, peak_keys: dict | None = None) -> dict:
    st = store.snapshot()
    t = engine.target
    phase = engine.phase()
    node = _node_view(t, phase, account)
    hosts = {"default": engine.srv.client_host(st), "choices": engine.srv.host_choices(st),
             "domain": st["settings"].get("awg_domain")}
    primary = Store.group_primary_exits(st)
    bot_name = telegram.bot.username()
    rows = _client_rows(st, account, Store.group_default_rates(st, primary), bot_name=bot_name, peak_keys=peak_keys)
    primary_ids = {u["id"] for u in primary.values()}
    managed_exits = _quality_exits(st, account)
    quality = [_quality_row(u, account) for u in managed_exits]
    group_options = st["routing"].get("balance") or {}
    exit_latency_threshold = group_options.get("group_latency", balance.GROUP_DEFAULTS["group_latency"])
    if account:
        active_by_exit = _active_exit_clients()
        available, pool_active = _visible_group_exits(st, account, active_by_exit=active_by_exit)
        accounting = engine.acct_state == "ok"
        upstreams = []
        skip = group_options.get("skip") or ()
        for u in managed_exits:
            uid = u["id"]
            owned = u["owner"] == account
            view = _upstream_view(st, u, set(), {})
            view.update(refs=[], fallback="block", effective="block", quota_action="notify",
                        scope="own" if owned else "shared", automatic=uid not in skip,
                        primary=owned and uid in primary_ids,
                        sharing=exit_sharing_view(u, engine, system=False) if owned else None,
                        active_clients=len(active_by_exit.get(uid, ())) if accounting else None)
            upstreams.append(view)
        return {"account": {"username": account, "role": "group"}, "demo": config.DRY_RUN,
                "group_telegram": tggroups.view(st, account, telegram.bot.link_username(notify.cfg_of(st))),
                "security": {"totp": bool(st.get("panel_accounts", {}).get(account, {}).get("totp")),
                             "session_hours": auth.SESSION_TTL // 3600},
                "target": {"exists": t.exists} if t else None,
                "engine": {"last_reconcile": engine.last_reconcile}, "phase": phase, "node_health": node,
                "clients": rows, "client_total": len(engine.clients), "bot_invites": bool(bot_name), "upstreams": upstreams,
                "group_traffic": {key: sum(row["traffic"].get(key, 0) for row in rows)
                                  for key in ("total_rx", "total_tx")},
                "hosts": hosts, "pool": [u for u in available if u["scope"] == "pool"],
                "key_exits": [u for u in available if u["scope"] == "key"],
                "pool_active_clients": pool_active, "exit_quality": quality,
                "exit_probe_targets": PROBE_TARGETS,
                "exit_latency_threshold": exit_latency_threshold,
                "balance_activity": _balance_overview(st, account, local_day),
                "panel": {"access": panel_access()}, "acct": {"state": engine.acct_state},
                "version": installed_release(),
                "can_create_clients": group_access.can_create(engine, st, account),
                "group_exit_warning": group_access.warning(st, account, time.time(),
                                                           include_revoked_grace=True) if rows else None,
                "routing": {"default": "block", "rules": []}, "lists": [], "settings": {}}
    bal_members = {m["id"] for m in engine.balance_members(st)}
    bal_counts = _counts(engine.bal)
    group_counts = _counts(getattr(engine, "group_bal", {}))
    return {
        "account": {"username": auth.SYSTEM_ACCOUNT, "role": "system"},
        "accounts": auth.account_summaries(st),
        "group_exit_warnings": group_access.warnings(st, time.time()),
        "bot_invites": bool(bot_name),
        "demo": config.DRY_RUN,
        "target": {"container": t.container, "kind": t.kind, "pid": t.pid, "iface": t.iface,
                   "conf": t.conf_path, "exists": t.exists} if t else None,
        "panel": {"url": panel_url(), "access": panel_access(),
                  "tls": tls.status(), "mode": config.AWG_MODE, "ip": engine.srv.public_host(st)},
        "target_error": engine.target_error,
        "engine": {"last_apply": engine.last_apply, "last_reconcile": engine.last_reconcile,
                   "last_error": engine.last_error, "ruleset_size": len(engine.ruleset)},
        "phase": phase,
        "node_health": node,
        "routing": st["routing"],
        "hosts": hosts,
        "global_effective": engine.resolve_client(engine.default_out(st, None), st, None),
        "settings": {**st["settings"], "telegram": notify.public_view(notify.cfg_of(st)),
                     "group_exit_days": group_access.days(st)},
        "country_presets": countries.view(),     # «Применить для …» и выбор страны в правиле
        "security": {"totp": bool(totp.load()), "session_hours": auth.SESSION_TTL // 3600,
                     "password_custom": bool(auth.custom_password())},
        "version": {**updates.status(), "update": selfupdate.status()},
        "month": month_key(),
        "notify_error": notifier.last_error,
        "notify_pending": len(notifier.pending),
        "tg_bot": telegram.bot.view(),
        # бот сейчас идёт запасным путём: выбранный не отвечает (notify.Paths, 1.23.0)
        "tg_path": notify.paths.view(notify.cfg_of(st)["via"]),
        "upstreams": [{**_upstream_view(st, u, bal_members, bal_counts), "primary": u["id"] in primary_ids,
                       "pool_access": u.get("pool_access"),
                       "sharing": exit_sharing_view(u, engine, system=True),
                       "group_clients": group_counts.get(u["id"], 0)}
                      for u in st["upstreams"]],
        "balance": {"members": sorted(bal_members), "new": engine.bal_new},
        "exit_quality": quality,
        "exit_probe_targets": PROBE_TARGETS,
        "exit_latency_threshold": exit_latency_threshold,
        "group_balance": {k: group_options.get(k, v) for k, v in balance.GROUP_DEFAULTS.items()},
        "group_balance_ranges": balance.GROUP_RANGES,
        "balance_activity": _balance_overview(st, None, local_day),
        "shaping": engine.shape_state and {k: v for k, v in engine.shape_state.items() if k != "sig"},
        "direct_traffic": engine.traffic.out_view("direct"),
        "server_traffic": engine.traffic.server_view(),
        "awg_engine": {"module": engine.module_info(), "server": engine.server_engine,
                       "exits_now": engine.exit_engine(st), "fallback": engine.kernel_fallback,
                       "forced": None if config.EXIT_ENGINE == "auto" else config.EXIT_ENGINE,
                       "old": engine.module_warn, "min": KERNEL_MIN, **server.engine_offer(t)},
        "acct": {"state": engine.acct_state, "error": engine.acct_error},
        # трафик по правилам за месяц (1.24.0): {id правила | "_default": [rx, tx]}; state — ok | light | off | None
        "rule_traffic": {"state": engine.racct_state, "rules": engine.traffic.rules_month(),
                         "quota_override": bool(st["settings"].get("light_stats")) and not engine._light_stats(st),
                         "limits": engine.limits_on()},       # ограничение скорости правил действует (1.24.0)
        # балансировка в правилах (1.24.0): {правило | «клиент|правило»: {id выхода: сколько клиентов на нём}}
        "rule_balance": {g: _counts(p) for g, p in (engine.rbal_plan or {}).items()},
        "lists": [{**routing.list_view(l), "refs": Store.list_refs(st, l["id"])} for l in st["lists"]],
        "sni": engine.sni_view(),
        "clients": rows,
        "client_total": len(rows),
        "events": engine.events[-40:][::-1],
        "country_codes": lists.COUNTRY_CODES,
    }


# ----------------------------------------------------------------- settings
@app.put("/api/settings")
def put_settings(req):
    body = req.json()
    quality = checks.balance_quality(body["balance_quality"]) if "balance_quality" in body else {}

    def fn(st):
        s = st["settings"]
        if quality:
            routing = st["routing"]
            routing["balance"] = {**(routing.get("balance") or {}), **quality}
        if "list_update_hours" in body:
            s["list_update_hours"] = checks.list_update_hours(body["list_update_hours"])
        if "group_exit_days" in body:
            s["group_exit_days"] = checks.group_exit_days(body["group_exit_days"])
        if "on_stop" in body:
            s["on_stop"] = checks.on_stop(body["on_stop"])
        if "light_stats" in body:
            s["light_stats"] = checks.flag(body["light_stats"])
        if "panel_name" in body:
            if v := checks.panel_name(body["panel_name"]):
                s["panel_name"] = v
            else:
                s.pop("panel_name", None)
        if "shaping" in body:
            if v := checks.shaping_limits(body["shaping"]):
                s["shaping"] = v
            else:
                s.pop("shaping", None)
        if "awg_domain" not in body:
            return False
        domain = checks.awg_domain(body["awg_domain"])
        changed = domain != s.get("awg_domain", "")
        if domain:
            s["awg_domain"] = domain
        else:
            s.pop("awg_domain", None)
        return changed

    if "group_exit_days" in body:
        with engine.lock:
            domain_changed = store.mutate(fn)
    else:
        domain_changed = store.mutate(fn)
    if quality or "shaping" in body or "group_exit_days" in body or "light_stats" in body:
        engine.trigger()
    if "awg_domain" in body:
        return {"ok": True, "awg_domain_changed": domain_changed}
    return {"ok": True}


@app.post("/api/reapply")
def reapply(req):
    engine.applied_hash = None
    engine._up_fail.clear()          # «Применить заново» — и выходы на паузе после ошибок пробуем сразу
    engine.trigger()
    return {"ok": True}


@app.get("/api/debug")
def debug(req):
    t = engine.target
    rules = routes = ""
    if t and not config.DRY_RUN:
        rules = (t.ns(["ip", "rule", "show"], check=False)).stdout
        parts = []
        for r in list(engine.rt.values()):
            table = str(config.TABLE_BASE + r.num)
            out = (t.ns(["ip", "route", "show", "table", table],
                                           check=False)).stdout
            parts.append(f"# table {table} ({r.iface})\n{out}")
        routes = "\n".join(parts)
    # большие наборы адресов сокращаем, чтобы страница не тормозила
    short, skip = [], 0
    for line in engine.ruleset.splitlines():
        if line.startswith("\t\t\t") and "goto" not in line:
            skip += 1
            if skip <= 2:
                short.append(line)
            elif skip == 3:
                short.append("\t\t\t…")
            continue
        skip = 0
        short.append(line)
    return {"ruleset": "\n".join(short), "ip_rules": rules, "routes": routes,
            "commands": getattr(engine._fake, "log", [])[-60:] if config.DRY_RUN else []}

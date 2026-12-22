"""Telegram: настройки уведомлений и управление панелью из бота. bot_ops — те же действия, что за
кнопками панели в браузере."""
from __future__ import annotations

import hashlib
import logging
import time
from types import SimpleNamespace

from .. import (checks, config, hostnet, notify,
                selfupdate, tgbot, tggroups, tgquality, tgschedule)
from ..checks import bad
from ..i18n import Msg, msg_of
from ..panel import (app, engine, notifier, panel_access, panel_url, store, tls, updates,
                     user_errors)
from ..store import Store
from ..tgcontrol import GroupControl
from ..version import VERSION
from . import auth, backup, clients, exits, routing

log = logging.getLogger("awgr")
# ---------------------------------------------------------------- telegram
def _tg_draft(body: dict) -> dict:
    """Настройки из формы поверх сохранённых (пустой токен = оставить прежний)."""
    st = store.snapshot()
    return checks.telegram(st, notify.cfg_of(st), body)


@app.put("/api/telegram")
def put_telegram(req):
    body = req.json()

    with store.lock:
        c = _tg_draft(body)
        # Номер чата нужен для личных уведомлений, управления и копий. Группы привязываются отдельно.
        if c["enabled"] and not c["token"]:
            bad("err.tg_incomplete", field="token")
        if c["enabled"] and not c["chat_id"] and (c["control"] or c["backup"] != "off" or any(c["events"].values())):
            bad("err.tg_incomplete", field="chat_id")
        if c["control"] and c["chat_id"].startswith("@"):
            # @имя можно освободить и занять другому человеку — команды только из чата с числовым ID.
            bad("err.tg_control_id", field="chat_id")
        store.mutate(lambda st: st["settings"].__setitem__("telegram", c))
    bot.wake.set()             # бот сразу видит новые настройки, не дожидаясь паузы
    return {"ok": True}


@app.post("/api/telegram/test")
def telegram_test(req):
    c = _tg_draft(req.json())
    if not (c["token"] and c["chat_id"]):
        bad("err.tg_incomplete")
    try:
        notify.send(c["token"], c["chat_id"], notify.render(c["lang"], "test", notifier.host_fn(store.snapshot())),
                    c["via"])
    except notify.NotifyError as e:
        bad(Msg("err.tg_failed", error=msg_of(e)), 502)
    return {"ok": True}


@app.post("/api/telegram/backup")
def telegram_backup(req):
    """Отправить резервную копию в чат сейчас (с настройками из формы)."""
    c = _tg_draft(req.json())
    if not (c["token"] and c["chat_id"]):
        bad("err.tg_incomplete")
    try:
        backup.send_backup(c)
    except notify.NotifyError as e:
        bad(Msg("err.tg_failed", error=msg_of(e)), 502)
    now = time.time()
    store.mutate(lambda st: st["settings"].setdefault("telegram", notify.defaults())
                 .update(backup_last=now, backup_error=None))
    return {"ok": True, "encrypted": bool(c["backup_pw"])}


@app.post("/api/telegram/detect")
def telegram_detect(req):
    c = _tg_draft(req.json())
    if not c["token"]:
        bad("err.tg_token")
    # Бот, который уже читает сообщения (управление или приглашения клиентов), забирает их сам — Telegram
    # отдаёт их кому-то одному, а второй запрос в это время получает 409. Тогда — чат, который бот видел.
    seen = bot.last_chat if bot.last_chat and bot.last_chat.get("bot") == c["token"].split(":", 1)[0] \
        and time.time() - bot.last_chat.get("t", 0) < DETECT_SEEN else None
    if seen and store.peek(lambda st: tggroups.known_chat(st, seen["id"], c)):
        seen = None
    try:
        # и здесь — без чатов клиентов и нажатий кнопок: бот, который не читает сообщения (или ждёт после 409), оставляет
        # их Telegram, и последним мог оказаться клиент — ему ушли бы уведомления, управление и копии с ключами
        chat = notify.detect_chat(c["token"], c["via"], accept=bot._seen)
    except notify.NotifyError as e:
        if not seen:
            bad(Msg("err.tg_failed", error=msg_of(e)), 502)
        chat = None
    chat = chat or (seen and {"id": seen["id"], "title": seen["title"]})
    if not chat:
        bad("err.tg_no_chat", 404)
    return chat


DETECT_SEEN = 600           # чат, который бот видел, годится для «Найти» 10 минут: «напишите боту и нажмите»


# --------------------------------------------------- управление из Telegram
def set_default_outbound(out: str) -> None:
    """«Сделать основным» в боте: выход по умолчанию для всех — балансировка выключается."""
    def fn(st):
        st["routing"]["default"] = checks.outbound(st, out)
        if (st["routing"].get("balance") or {}).get("on"):
            st["routing"]["balance"]["on"] = False
    store.mutate(fn)
    engine.trigger()


def _list_name(lid) -> str:
    l = Store.lst(store.snapshot(), lid or "")
    if not l:
        return str(lid or "?")
    return l["source"].upper() if l["kind"] == "country" else (l.get("name") or l["id"])


def _bot_status() -> dict:
    st = store.snapshot()
    t = engine.target
    ts = tls.status()
    return {"host": notifier.host_fn(st), "server_ok": bool(t and t.exists and not engine.target_error),
            "month_bytes": sum(engine.traffic.used(c["public_key"], "month") for c in engine.clients),
            "server_traffic": engine.traffic.server_view(),
            "version": updates.status(),
            "cert_until": ts.get("expires") if ts.get("active") in ("letsencrypt", "custom") else None}


def _bot_host_info() -> dict:
    """Экран бота «Сервер › Состояние»: версия AWG, адреса, время работы и память хоста."""
    awg, v4 = "", None
    try:
        sv = engine.srv.server_view()
        awg = sv.get("version") or ""
        addrs = sv.get("addrs") or {}
        v4 = addrs.get("v4")
    except Exception as e:  # noqa: BLE001 — сервер не найден: показываем то, что есть
        log.info("bot host info: %s", e)
    m = engine.module_info()
    return {"awg": awg, "v4": v4 or engine.public_v4, "v4_state": engine.public_v4_state,
            "engine": {"server": engine.server_engine, "version": m.get("version") if m.get("loaded") else None},
            "dns": engine.dns_view(),
            "uptime": hostnet.uptime(), "memory": hostnet.memory()}


def _bot_backup(c: dict) -> None:
    backup.send_backup(c)
    now = time.time()
    store.mutate(lambda st: st["settings"].setdefault("telegram", notify.defaults())
                 .update(backup_last=now, backup_error=None))


def _bot_health(uid: str) -> dict:
    target = engine.target
    if target is None or not target.exists:
        return {"state": "monitor_unavailable"}
    return engine.health.get(uid, {})


def _bot_probe(out: str, *, group=False) -> dict:
    result = engine.probe(out, exact=out != "direct")
    if getattr(result.get("error"), "key", None) == "quality.transport_down":
        # Трафик мог уйти на резерв по квоте или из-за ручного отключения.
        return {"ok": False, "error": Msg("quality.monitor_unavailable")}
    if group and not result.get("ok"):
        return {"ok": False, "error": Msg("quality.no_reply")}
    return result


def _bot_exit_quality(uid: str) -> dict:
    from . import state

    u = Store.upstream(store.snapshot(), uid)
    if not u:
        raise tgbot.BotError("gone_exit")
    row = state._quality_row(u, None)
    row["timeline"] = engine.exit_availability.last_hour([uid], None, time.time())["exits"][uid]
    return row


# Действия для бота — те же функции, что за кнопками панели в браузере.
bot_ops = SimpleNamespace(
    version=VERSION,
    snapshot=store.snapshot,
    status=_bot_status,
    host_info=_bot_host_info,
    clients=lambda: list(engine.clients),
    refresh_clients=engine.reconcile_soon,
    resolve=engine.resolve,
    health=_bot_health,
    over_quota=engine.over_quota,
    ranking=lambda month: tggroups.group_ranking(store.snapshot(), engine.traffic, month),
    traffic_month=lambda pk: engine.traffic.used(pk, "month"),
    traffic_view=engine.traffic.view,
    out_view=engine.traffic.out_view,
    acct_ok=lambda: engine.acct_state == "ok",
    used=engine.traffic.used,
    client_out=lambda pk: engine.default_out(store.snapshot(), pk),
    balanced=lambda pk: engine.policy_for(store.snapshot(), pk)["balanced"] and pk in engine.bal,
    set_enabled=clients.set_client_enabled,
    apply_limits=clients.apply_limits,
    add_client=lambda name: user_errors(lambda: engine.srv.add_client(name)),
    delete_client=clients.delete_user,
    vpn_host=lambda: store.peek(engine.srv.client_host),   # «VPN-сервер» на картинке меню — адрес из конфигов
    panel=lambda: {"url": panel_url(), "ssh": panel_access() == "ssh", "port": config.PANEL_PORT,
                   "host": engine.srv.public_host(store.snapshot()),
                   "user": config.SSH_USER, "sport": config.SSH_PORT},
    client_config=lambda pk: user_errors(lambda: engine.srv.client_config(pk)),
    share=clients.ensure_share,
    share_pk=clients.share_pk,
    share_info=clients.share_info,
    client_name=lambda pk: next((x.get("name") for x in engine.clients if x["public_key"] == pk), ""),
    invite=lambda pk: clients.bot_invite(next(iter(store.peek(lambda st: [
        k for k, v in st.get("shares", {}).items() if v.get("pk") == pk])), "")),
    set_default=set_default_outbound,
    probe=_bot_probe,
    exit_quality=_bot_exit_quality,
    trace=lambda target: routing.trace_target(None, target),
    list_name=_list_name,
    backup=_bot_backup,
    update_info=updates.status,
    update_state=selfupdate.status,
    start_update=lambda latest: selfupdate.start(VERSION, latest),
    audit=lambda msg: engine.event("info", msg),
)
bot = tgbot.Bot(store, bot_ops, engine.stop_ev)
bot.group_links = True
notifier.client_fn = bot.remind         # напоминания клиентам в их чаты с ботом (срок, лимит)
group_notifications = tggroups.GroupNotifications(store, engine, notifier)
notifier.group_client_fn = group_notifications.client_event
notifier.group_exit_quota_fn = group_notifications.exit_quota_event
engine.telegram_groups = group_notifications


def _group_identity(chat: str, cfg: dict):
    def find(st):
        current = notify.cfg_of(st)
        if not tggroups.enabled(current) or current["token"] != cfg["token"]:
            return None
        for account, group in st.get("telegram_groups", {}).items():
            if tggroups.binding(st, account, current) == chat:
                link = group["link"]
                return account, link["id"], link.get("lang") or current["lang"]
        return None
    return store.peek(find)


def _group_bot_ops(account: str, chat: str, link_id: str, token: str):
    def scoped(scope, fn, **params):
        with engine.lock:
            st = store.snapshot()
            cfg = notify.cfg_of(st)
            if not (cfg["control"] and cfg["token"] == token and tggroups.enabled(cfg)
                    and tggroups.binding(st, account, cfg) == chat
                    and st["telegram_groups"][account]["link"]["id"] == link_id):
                bad("err.forbidden", 403)
            auth._account_permission(st, account, scope, params)
            return fn(st)

    def client(pk, fn):
        return scoped("client", fn, pk=pk)

    def req(**body):
        return SimpleNamespace(account=account, json=lambda: body)

    def own_clients(st):
        return [c.copy() for c in engine.clients if st.get("client_owners", {}).get(c["public_key"]) == account]

    def month_clients(st, month):
        return [(c["public_key"], tgbot.Bot._name(c), engine.traffic.month(c["public_key"], month))
                for c in own_clients(st)]

    def group_state(st):
        return {"limits": {pk: limit for pk, limit in st.get("limits", {}).items()
                           if st.get("client_owners", {}).get(pk) == account},
                "upstreams": [{"id": u["id"], "name": u["name"], "num": u["num"]}
                              for u in st["upstreams"] if account in Store.full_exit_groups(u)]}

    def group_exits(st):
        from . import state

        primary = Store.group_primary_exits(st).get(account) or {}
        rows = []
        for u in state._quality_exits(st, account):
            uid = u["id"]
            health = _bot_health(uid)
            status = state._pool_exit_status(st, u, ())
            if health.get("state") == "monitor_unavailable":
                status = "monitor_unavailable"
            elif not health:
                status = "checking"
            rows.append({"id": uid, "name": u["name"], "own": u.get("owner") == account,
                         "enabled": u.get("enabled", True), "primary": uid == primary.get("id"),
                         **tgquality.summary(status, health),
                         "grants": len(u.get("shared_groups", ())) if u.get("owner") == account else None})
        return rows

    def group_overview(st):
        rows = own_clients(st)
        return {"clients": rows, "exits": group_exits(st),
                "bytes": sum(engine.traffic.used(row["public_key"], "total") for row in rows)}

    def recent_balance(st):
        from .state import _group_journal_row

        owners = st.get("client_owners", {})
        current_exits = {u["id"]: u for u in st["upstreams"]}
        skip = set((st["routing"].get("balance") or {}).get("skip") or [])
        return [row for event in engine.balance_journal.recent_for(account)
                if (row := _group_journal_row(event, account, owners, current_exits, skip))][:8]

    def exit_stats(st, uid):
        u = Store.upstream(st, uid)
        stats = {"quota": u.get("quota"), "month": None, "active": None, "speed": None,
                 "cap": [u.get("rate_up"), u.get("rate_down")]}
        if engine.acct_state == "ok":
            stats["month"] = engine.traffic.out_used(uid)
            stats["active"] = sum(uid in routes and st.get("client_owners", {}).get(pk) == account
                                  for pk, routes in engine.recent_client_exits.items())
            if u.get("enabled", True) and engine._group_exit_available(st, u, ()):
                stats["speed"] = engine.balancer.rate(uid)
        return stats

    def exit_quality(uid):
        from . import state

        # Чтение SQLite не должно удерживать блокировку маршрутизации. После него
        # повторно проверяем привязку чата, права группы и владельца истории.
        owner = scoped("manage-exit", lambda st: Store.upstream(st, uid)["owner"], uid=uid)
        timeline = engine.exit_availability.last_hour([uid], owner, time.time())["exits"][uid]

        def result(st):
            u = Store.upstream(st, uid)
            if u.get("owner") != owner:
                bad("err.forbidden", 403)
            row = state._quality_row(u, account)
            if row["status"] == "stable" and not u.get("verified"):
                row["status"] = "checking"
            primary = Store.group_primary_exits(st).get(account) or {}
            return {**row, "timeline": timeline, "own": owner == account, "enabled": u.get("enabled", True),
                    "primary": uid == primary.get("id")}

        return scoped("manage-exit", result, uid=uid)

    def change_sharing(st, uid, body):
        request = req(**body)
        request.account_generation = st["panel_accounts"][account]["generation"]
        return exits.edit_exit_sharing(request, uid)["sharing"]

    def group_out(st, pk):
        effective = engine.resolve_client(engine.default_out(st, pk), st, pk)
        if isinstance(effective, int) and not any(u["num"] == effective and account in Store.full_exit_groups(u)
                                                   for u in st["upstreams"]):
            return "pool"
        return effective

    def exit_action(uid, op):
        scope, body = ("exit", {"primary": True}) if op == "gp" else ("manage-exit", {"enabled": op == "ge"})
        return scoped(scope, lambda _: exits.edit_upstream(req(**body), uid), uid=uid)

    def probe_exit(out):
        uid = out.removeprefix("up:")
        scoped("manage-exit", lambda _: None, uid=uid)
        result = _bot_probe("up:" + uid, group=True)
        return scoped("manage-exit", lambda _: result, uid=uid)

    def invite(pk):
        return client(pk, lambda st: clients.bot_invite(next(
            (key for key, link in st.get("shares", {}).items() if link.get("pk") == pk), "")))

    return SimpleNamespace(
        snapshot=lambda: scoped("session", group_state), clients=lambda: scoped("session", own_clients),
        overview=lambda: scoped("session", group_overview),
        balance_rows=lambda: scoped("session", recent_balance),
        refresh_clients=engine.reconcile_soon,
        month=lambda mk, lang: scoped("session", lambda st: tggroups.month_data(st, engine.traffic, account, mk, lang)),
        rank=lambda mk: scoped("session", lambda st: tggroups.own_rank(st, engine.traffic, mk, account)),
        month_clients=lambda mk: scoped("session", lambda st: month_clients(st, mk)),
        client_month=lambda pk, mk, lang: client(
            pk, lambda st: tggroups.month_data(st, engine.traffic, account, mk, lang, client=pk)),
        exits=lambda: scoped("session", group_exits), exit_action=exit_action,
        panel=lambda: {"url": panel_url(), "ssh": panel_access() == "ssh"}, probe=probe_exit,
        exit_stats=lambda uid: scoped("manage-exit", lambda st: exit_stats(st, uid), uid=uid),
        exit_quality=exit_quality,
        exit_sharing=lambda uid: scoped("exit", lambda _: exits.get_exit_sharing(req(), uid), uid=uid),
        set_exit_sharing=lambda uid, **body: scoped("exit", lambda st: change_sharing(st, uid, body), uid=uid),
        add_client=lambda name: scoped("create-client", lambda _: clients.add_user(req(name=name))["public_key"]),
        set_enabled=lambda pk, on: client(pk, lambda _: clients.edit_user(req(enabled=on), pk)),
        apply_limits=lambda pk, exp, quota, period: client(
            pk, lambda _: clients.apply_limits(pk, exp, quota, period, owner=account)),
        delete_client=lambda pk: client(pk, lambda _: clients.delete_user(pk, owner=account)),
        client_config=lambda pk: client(pk, lambda _: clients.user_config(req(), pk)),
        client_out=lambda pk: client(pk, lambda st: group_out(st, pk)),
        traffic_month=lambda pk: client(pk, lambda _: engine.traffic.used(pk, "month")),
        traffic_view=lambda pk: client(pk, lambda _: engine.traffic.view(pk)),
        used=lambda pk, period: client(pk, lambda _: engine.traffic.used(pk, period)),
        balanced=lambda pk: client(pk, lambda st: bool(engine.policy_for(st, pk).get("group"))),
        share=lambda pk: client(pk, lambda _: clients.create_share(req(), pk)["url"]),
        invite=invite, audit=lambda msg: engine.event("info", msg),
    )


bot.group_control = GroupControl(_group_identity, _group_bot_ops)


def _client_targets(st: dict, cfg: dict) -> dict[str, tgschedule.Target]:
    now = time.time()
    current_bot = tggroups.bot_id(cfg)
    active = {c["public_key"] for c in engine.clients if c["enabled"]}
    links = bot.client_links(st).items()
    shares, limits = st.get("shares", {}), st.get("limits", {})
    result = {}
    for chat, link in links:
        pk = link.get("pk")
        expires = limits.get(pk, {}).get("expires")
        if (pk in active and (not expires or expires > now) and shares.get(link.get("tok"), {}).get("pk") == pk
                and link.get("bot", (bot._st.get("me") or {}).get("bot")) == current_bot):
            binding = hashlib.sha256(f"{link['tok']}:{pk}".encode()).hexdigest()
            result[chat] = tgschedule.Target(chat, link.get("lang") or "en", binding)
    return result


scheduler = tgschedule.Scheduler(store, engine, _client_targets)


def _group_account(req) -> str:
    account = auth.request_account(req)
    if not account:
        bad("err.forbidden", 403)
    return account


@app.post("/api/group/telegram/link", scope="session")
def group_telegram_link(req):
    account = _group_account(req)
    cfg = store.peek(notify.cfg_of)
    if not tggroups.enabled(cfg):
        bad("err.tg_group_disabled", 409)
    username = bot.link_username(cfg)
    if not username:
        bad("err.tg_link_unavailable", 409)
    return {"url": tggroups.invite(store, account, req.account_generation, username, tggroups.bot_id(cfg)),
            "expires_in": tggroups.LINK_TTL}


@app.delete("/api/group/telegram/link", scope="session")
def group_telegram_unlink(req):
    tggroups.unlink(store, _group_account(req), req.account_generation)
    return {"ok": True}


@app.put("/api/group/telegram/events", scope="session")
def group_telegram_events(req):
    tggroups.set_preferences(store, _group_account(req), req.account_generation, req.json())
    return {"ok": True}


@app.get("/api/telegram/campaigns")
def telegram_campaigns(req):
    return scheduler.view()


@app.put("/api/telegram/campaigns/timezone")
def telegram_campaign_timezone(req):
    scheduler.timezone(req.json().get("timezone"))
    return {"ok": True}


@app.post("/api/telegram/campaigns")
def telegram_create_campaign(req):
    return {"id": scheduler.create(req.json())}


@app.post("/api/telegram/campaigns/preview")
def telegram_campaign_preview(req):
    return tgschedule.preview(req.json(limit=128 * 1024))


@app.get("/api/telegram/campaigns/{cid}")
def telegram_campaign_draft(req, cid):
    return scheduler.draft(cid)


@app.put("/api/telegram/campaigns/{cid}")
def telegram_edit_campaign(req, cid):
    return {"id": scheduler.edit(cid, req.json())}


@app.delete("/api/telegram/campaigns/{cid}")
def telegram_cancel_campaign(req, cid):
    scheduler.cancel("campaigns", cid)
    return {"ok": True}


@app.post("/api/telegram/campaigns/{cid}/resume")
def telegram_resume_campaign(req, cid):
    scheduler.resume(cid)
    return {"ok": True}


@app.delete("/api/telegram/startup/{audience}")
def telegram_cancel_startup(req, audience):
    scheduler.cancel("startup", audience)
    return {"ok": True}

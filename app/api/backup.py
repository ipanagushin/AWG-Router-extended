"""Резервная копия: скачать, отправить в Telegram по расписанию, расшифровать и восстановить. Поля копии
проверяют те же функции, что ввод в панели (checks.py)."""
from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import re
import secrets
import threading
import time

from .. import (awgconf, awgserver, checks, cps, group_access, notify,
                system, users)
from ..checks import bad
from ..i18n import Msg, msg_of, to_json
from ..panel import (app, engine, notifier, store)
from ..store import DEFAULT_STATE, Store, new_id
from ..tgschedule import backup_schedule, clean_schedule
from ..version import VERSION
from . import auth

log = logging.getLogger("awgr")
# ------------------------------------------------------- резервная копия
BACKUP_FORMAT = "awg-router-backup"
SHARED_EXIT_BACKUP_FORMAT = "awg-router-backup-shared-exits"
SERVER_FILES = ("clientsTable", "wireguard_psk.key", "wireguard_server_public_key.key")


@app.get("/api/backup")
def get_backup(req):
    return make_backup()


@app.post("/api/backup/encrypted")
def get_backup_encrypted(req):
    """«Скачать копию» с паролем: тот же JSON, зашифрованный так же, как копии в Telegram
    (openssl, открывается «Восстановить из файла» с этим паролем)."""
    pw = str(req.json().get("password") or "")
    if not 8 <= len(pw) <= 128:
        bad("err.backup_pw")
    b = make_backup()
    data = json.dumps(b, ensure_ascii=False, indent=1).encode()
    return {"data": base64.b64encode(notify.encrypt(data, pw)).decode(), "host": b.get("host") or ""}


def make_backup() -> dict:
    from . import telegram

    srv = None
    with engine.lock:
        st = store.snapshot(texts=True)      # тексты ручных списков — в самой копии, как до 1.21.0
        links = telegram.bot.client_links(st)
        if links or "telegram_client_links" in st or "telegram_groups" in st:
            st["telegram_bindings"] = _telegram_bindings(st, links)
        t = engine.target
        if t and t.exists:
            conf = os.path.basename(t.conf_path)
            files = {name: text for name in (conf,) + SERVER_FILES
                     if (text := t.read_file(f"{t.dir}/{name}")) is not None}
            srv = {"kind": t.kind, "conf": conf, "files": files}
    rates = Store.group_default_rates(st)
    st.pop("telegram_groups", None)
    st.pop("telegram_client_links", None)
    st.pop("external_tokens", None)
    if "telegram_schedule" in st:
        st["telegram_schedule"] = backup_schedule(st)
    shared = {name for u in st["upstreams"] for name in u.get("shared_groups", ())}
    accounts = st.pop("panel_accounts", {})
    warnings = {name: outage["warn_at"] for name, outage in st.pop("group_exit_outages", {}).items()
                if name in accounts and outage.get("reason") == "revoked"}
    if warnings:
        st["revoked_exit_warnings"] = warnings
    has_shared_exits = shared or warnings or any(c.get("shared_fixed_exit") for c in st["clients"].values())
    owners = st.pop("client_owners", {})
    groups = {name: {"clients": [], "exits": []} for name in sorted(accounts)}
    for pk, name in sorted(owners.items()):
        if name in groups:
            groups[name]["clients"].append(pk)
    scopes = {}
    if any((u.get("pool_access") or {}).get("scope") == "owner" for u in st["upstreams"]):
        keys = set(owners) | set(st["keys"]) | set(st["clients"])
        if srv and (text := srv["files"].get(srv["conf"])):
            keys.update(p.public_key for p in awgserver.parse(text).peers if awgconf.KEY_RE.fullmatch(p.public_key))
        for u in st["upstreams"]:
            if (u.get("pool_access") or {}).get("scope") != "owner":
                continue
            owner = u.get("owner")
            scopes[u["id"]] = {"group": owner is not None, "clients": sorted(pk for pk in keys if owners.get(pk) == owner)}
    for u in st["upstreams"]:
        owner = u.pop("owner", None)
        if owner in groups:
            groups[owner]["exits"].append(u["id"])
        u.pop("verified", None)
        u.pop("share_revision", None)
    for name, group in groups.items():
        account = accounts[name]
        if account.get("primary_exit") in group["exits"]:
            group["primary_exit"] = account["primary_exit"]
        if name in shared and not group["exits"] and name in rates:
            group["last_rates"] = rates[name]
        elif account.get("last_rates"):
            group["last_rates"] = account["last_rates"]
        if "allow_no_exit" in account:
            group["allow_no_exit"] = account["allow_no_exit"]
    st["groups"] = groups
    if scopes:
        # Older panels use these allowlists when they cannot restore group ownership.
        st["pool_access_backup"] = {"group_clients": sorted(owners), "exits": scopes}
    return {"format": SHARED_EXIT_BACKUP_FORMAT if has_shared_exits else BACKUP_FORMAT,
            "version": 1, "panel_version": VERSION, "created": time.time(),
            "host": engine.srv.public_host(st), "state": st, "traffic": engine.traffic.export(),
            "server": srv}


def _telegram_bindings(st, links):
    from .. import tggroups

    bot = tggroups.bot_id(notify.cfg_of(st))
    groups = {}
    for name, group in st.get("telegram_groups", {}).items():
        account = st.get("panel_accounts", {}).get(name)
        if not account:
            continue
        link = group.get("link") or {}
        entry = {"events": group.get("events", {})}
        if bot and link.get("bot") == bot and link.get("generation") == account["generation"]:
            entry["chat"], entry["lang"] = link["chat"], link.get("lang", "en")
        groups[name] = entry
    clients = {chat: {key: link.get(key) for key in ("pk", "tok", "lang", "t")}
               for chat, link in links.items() if bot and link.get("bot", bot) == bot
               and st.get("shares", {}).get(link.get("tok"), {}).get("pk") == link.get("pk")}
    return {"bot": bot, "groups": groups, "clients": clients}


def _clean_telegram_bindings(raw, st):
    from .. import tggroups

    if not isinstance(raw, dict) or any(not isinstance(raw.get(key), dict) for key in ("groups", "clients")):
        bad(Msg("err.backup_field", field="telegram_bindings"))
    cfg = notify.cfg_of(st)
    bot = tggroups.bot_id(cfg)
    match = bool(bot and raw.get("bot") == bot)

    def private_chat(value):
        return isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value) is not None

    def language(value):
        return value if isinstance(value, str) and value in notify.LANGS else "en"

    groups, clients, seen = {}, {}, set()
    for name, entry in raw["groups"].items():
        if name not in st.get("groups", {}) or not isinstance(entry, dict):
            continue
        prefs = entry.get("events") or {}
        group = {"events": {k: v for k, v in prefs.items() if k in tggroups.PREFERENCES and type(v) is bool}
                 if isinstance(prefs, dict) else {}}
        chat = entry.get("chat")
        if match and private_chat(chat) and chat not in seen:
            group["link"] = {"chat": chat, "bot": bot, "lang": language(entry.get("lang"))}
            seen.add(chat)
        groups[name] = group
    for chat, link in raw["clients"].items():
        if not match or not private_chat(chat) or not isinstance(link, dict):
            continue
        tok = link.get("tok")
        pk = st["shares"].get(tok, {}).get("pk") if isinstance(tok, str) else None
        if pk and pk == link.get("pk"):
            stamp = link.get("t")
            clients[chat] = {"pk": pk, "tok": tok, "lang": language(link.get("lang")),
                             "bot": bot, "t": stamp if type(stamp) in (int, float) and 0 <= stamp <= 1e12 else 0}
    return {"groups": groups, "clients": clients}


def send_backup(c: dict) -> None:
    """Копия в Telegram: тот же JSON, что «Скачать копию»; с паролем — зашифрованный openssl."""
    b = make_backup()
    data = json.dumps(b, ensure_ascii=False, indent=1).encode()
    host = re.sub(r"[^\w.-]+", "_", str(b.get("host") or "server"))
    name = f"awg-router-backup-{host}-{time.strftime('%Y-%m-%d')}.json"
    key = "backup"
    if c.get("backup_pw"):
        data, name, key = notify.encrypt(data, c["backup_pw"]), name + ".enc", "backup_enc"
    notify.send_document(c["token"], c["chat_id"], name, data,
                         notify.render(c["lang"], key, notifier.host_fn(store.snapshot())), c.get("via", "direct"))


_backup_try = 0.0


def backup_tick(now: float | None = None) -> bool:
    """Плановая копия, если пора. Неудача — повтор не раньше чем через час. True — отправлено."""
    global _backup_try
    now = time.time() if now is None else now
    c = notify.cfg_of(store.snapshot())
    period = notify.BACKUP_PERIODS.get(c["backup"], 0)
    if not (period and c["enabled"] and c["token"] and c["chat_id"]):
        return False
    # запас 10 минут: проверка раз в 15 минут не должна сдвигать расписание на сутки вперёд
    last = c.get("backup_last")
    if (last and now - last < period - 600) or now - _backup_try < 3600:
        return False
    _backup_try = now
    err = None
    try:
        send_backup(c)
    except Exception as e:  # noqa: BLE001
        err = to_json(msg_of(e))       # Msg — в виде {"$t": …}: переведёт браузер
        log.warning("telegram backup: %s", e)
    store.mutate(lambda st: st["settings"].setdefault("telegram", notify.defaults()).update(
        {"backup_error": err} if err else {"backup_last": now, "backup_error": None}))
    return err is None


def backup_loop() -> None:
    engine.stop_ev.wait(120)
    while not engine.stop_ev.is_set():
        try:
            backup_tick()
        except Exception:  # noqa: BLE001
            log.exception("backup")
        engine.stop_ev.wait(900)


# Копия больше обычного предела запроса (web.MAX_BODY, 4 МБ): тысяча клиентов с историей трафика или большие ручные
# списки — 4–5 МБ, а зашифрованная в base64 ещё на треть больше. Только эти два адреса и только после входа
BACKUP_BODY = 24 * 1024 * 1024


@app.post("/api/backup/decrypt")
def decrypt_backup(req):
    """Зашифрованная копия из Telegram → JSON для обычного восстановления."""
    body = req.json(BACKUP_BODY)
    try:
        data = base64.b64decode(str(body.get("data") or ""), validate=True)
    except (ValueError, binascii.Error):
        bad("err.backup_format")
    if not data.startswith(notify.ENC_MAGIC):
        bad("err.backup_format")
    plain = notify.decrypt(data, str(body.get("password") or ""))
    try:
        b = json.loads(plain) if plain is not None else None
    except (ValueError, RecursionError):
        b = None
    if not isinstance(b, dict):
        bad("err.backup_password")
    return {"backup": b}


def restore_state(st: dict, new: dict, *, keep_live_group_pauses: bool = False) -> None:
    """Состояние из копии вместо текущего. Адреса и название этого сервера важнее, чем в копии (переезд): и свои из
    панели, и отсутствие своих — тогда остаётся PUBLIC_HOST из .env, а не IP старого сервера в конфигах, ссылке
    и сертификате. Адрес клиента из копии (#37) остаётся, только если он есть и у этого сервера."""
    own = {k: st["settings"].get(k) for k in ("public_host", "client_host", "awg_domain", "extra_hosts", "panel_name")}
    accounts = st.get("panel_accounts", {})
    external_tokens = st.get("external_tokens")
    live_warnings = {name: row for name, row in st.get("group_exit_outages", {}).items() if row.get("reason") == "revoked"} \
        if keep_live_group_pauses else {}
    paused = {pk for pk, limit in st.get("limits", {}).items() if limit.get("auto_off") == group_access.AUTO_OFF} \
        if keep_live_group_pauses else set()
    if "groups" not in new:
        for name, rates in Store.group_default_rates(st).items():
            if name in accounts and rates:
                accounts[name]["last_rates"] = rates
    owners = st.get("client_owners", {})
    old_bot = notify.cfg_of(st)["token"].partition(":")[0]
    old_groups, old_links = st.get("telegram_groups"), st.get("telegram_client_links")
    old_schedule = backup_schedule(st) if "telegram_schedule" in st else None
    exits = {u["id"]: u for u in st.get("upstreams", [])}
    st.clear()
    st.update(new)
    groups = st.pop("groups", None)
    pool_backup = st.pop("pool_access_backup", {})
    if groups is None:
        restore_legacy_groups(st, accounts, owners, exits, pool_backup)
    else:
        restore_groups(st, accounts, exits, groups)
    if accounts:
        st["panel_accounts"] = accounts
    if external_tokens:
        st["external_tokens"] = external_tokens
    current_bot = notify.cfg_of(st)["token"].partition(":")[0]
    if "telegram_schedule" not in st and old_schedule and old_bot == current_bot:
        st["telegram_schedule"] = clean_schedule(old_schedule)
    if (bindings := st.pop("telegram_bindings", None)) is not None:
        st["telegram_client_links"] = {chat: link.copy() for chat, link in bindings["clients"].items()}
        st["telegram_groups"] = groups = {}
        for name, group in bindings["groups"].items():
            groups[name] = {"events": group["events"].copy()}
            if link := group.get("link"):
                account = accounts[name]
                groups[name]["link"] = {**link, "generation": account["generation"], "id": secrets.token_hex(12)}
                if not account.get("hash"):
                    groups[name]["link"]["pending_setup"] = True
    elif old_bot == current_bot:
        if old_groups is not None:
            st["telegram_groups"] = old_groups
        if old_links is not None:
            st["telegram_client_links"] = {chat: link for chat, link in old_links.items()
                                          if (st.get("shares", {}).get(link.get("tok")) or {}).get("pk") == link.get("pk")}
    elif old_bot or old_links is not None:
        st["telegram_client_links"] = {}
    for name, at in st.pop("revoked_exit_warnings", {}).items():
        if name not in live_warnings or live_warnings[name]["warn_at"] > at:
            live_warnings[name] = {"warn_at": at, "reason": "revoked"}
    if live_warnings:
        st["group_exit_outages"] = live_warnings
    if keep_live_group_pauses:
        limits = st.setdefault("limits", {})
        for limit in limits.values():
            if limit.get("auto_off") == group_access.AUTO_OFF:
                limit["auto_off"] = None
        for pk in paused:
            limits.setdefault(pk, {})["auto_off"] = group_access.AUTO_OFF
    for k, v in own.items():
        st["settings"].pop(k, None)
        if v:
            st["settings"][k] = v
    ok = set(engine.srv.host_choices(st))
    st["chost"] = {k: v for k, v in (st.get("chost") or {}).items() if v in ok}


def restore_groups(st: dict, accounts: dict, exits: dict, groups: dict) -> None:
    owned_exits = {}
    owned_clients = {}
    for name, group in groups.items():
        if name not in accounts:
            accounts[name] = {"enabled": False, "generation": secrets.token_hex(16)}
        account = accounts[name]
        for field in ("primary_exit", "last_rates"):
            account.pop(field, None)
            if field in group:
                account[field] = group[field]
        if "allow_no_exit" in group:
            account["allow_no_exit"] = group["allow_no_exit"]
        owned_clients.update(dict.fromkeys(group["clients"], name))
        owned_exits.update(dict.fromkeys(group["exits"], name))
    if owned_clients:
        st["client_owners"] = owned_clients
    for u in st["upstreams"]:
        if owner := owned_exits.get(u["id"]):
            u["owner"] = owner
            if u.get("shared_groups") or exits.get(u["id"], {}).get("share_revision"):
                u["share_revision"] = new_id("s")
            previous = exits.get(u["id"], {})
            if previous.get("owner") == owner and previous.get("verified") and previous.get("config") == u["config"]:
                u["verified"] = True


def restore_legacy_groups(st: dict, accounts: dict, owners: dict, exits: dict, pool_backup: dict) -> None:
    owned = {pk: name for pk, name in owners.items() if pk in st.get("keys", {}) and name in accounts}
    if owned:
        st["client_owners"] = owned
    archived_groups = set(pool_backup.get("group_clients", []))
    lost_group = (archived_groups | owners.keys()) - owned.keys()
    for u in st.get("upstreams", []):
        previous = exits.get(u["id"], {})
        if previous.get("owner") in accounts:
            u["owner"] = previous["owner"]
            if previous.get("verified") and previous.get("config") == u["config"]:
                u["verified"] = True
        access = u.get("pool_access")
        if access and access["scope"] == "owner":
            saved = pool_backup.get("exits", {}).get(u["id"])
            owner = u.get("owner")
            if saved is None:
                context_changed = not previous or bool(lost_group)
            else:
                current_members = {pk for pk in archived_groups if owner and owned.get(pk) == owner}
                context_changed = lost_group or saved["group"] != bool(owner) or current_members - set(saved["clients"])
            if context_changed:
                # У копии нет аккаунтов. При переносе сохраняем круг разрешённых клиентов по ключам.
                access["scope"] = "selected"
                access["clients"] = sorted(set(access["clients"]) | set((saved or {}).get("clients", [])))


def clean_backup_groups(groups: dict, st: dict) -> dict:
    at = checks.backup_field
    known_exits = {u["id"] for u in st["upstreams"]}
    seen_exits, seen_clients = set(), set()
    result = {}

    def fail(path: str):
        bad(Msg("err.backup_field", field=path))

    for name, group in groups.items():
        path = f"groups.{name[:32]}"
        if name == auth.SYSTEM_ACCOUNT:
            bad(Msg("err.backup_group_conflict", name=name))
        at(path, lambda: auth.group_username(name))
        if not isinstance(group, dict):
            fail(path)
        clients = at(path + ".clients", lambda: checks.client_keys(group.get("clients")))
        if seen_clients.intersection(clients):
            fail(path + ".clients")
        seen_clients.update(clients)
        exits = group.get("exits")
        if not isinstance(exits, list) or any(not isinstance(uid, str) or uid not in known_exits for uid in exits):
            fail(path + ".exits")
        if seen_exits.intersection(exits):
            fail(path + ".exits")
        seen_exits.update(exits)
        entry = {"clients": clients, "exits": list(dict.fromkeys(exits))}
        if "allow_no_exit" in group:
            entry["allow_no_exit"] = at(path + ".allow_no_exit", lambda: checks.flag(group["allow_no_exit"]))
        if "primary_exit" in group:
            if group["primary_exit"] not in exits:
                fail(path + ".primary_exit")
            entry["primary_exit"] = group["primary_exit"]
        if "last_rates" in group:
            rates = group["last_rates"]
            if not isinstance(rates, dict):
                fail(path + ".last_rates")
            if caps := at(path + ".last_rates", lambda: checks.rates(rates)):
                entry["last_rates"] = {key: value for key, value in caps.items() if value is not None}
        result[name] = entry
    return result


def clean_backup_state(new: dict) -> dict:
    """Состояние из резервной копии → проверенное состояние.

    Каждое поле проходит те же проверки, что и при вводе в панели (checks.py, для настроек сервера — users.py):
    идентификаторы из файла попадают в имена наборов nftables, интерфейсов и файлов, поэтому ничего не берём «как
    есть». Неверное поле — ошибка с его именем (checks.backup_field); где копии прощалось и раньше — значение по
    умолчанию (checks.forgive). Здесь же чинится то, что прежние выпуски сохраняли иначе: круги резервов, «как
    резерв» у квоты, прежние имена шаблонов маскировки, IPv6 DNS, подписи правил с именем выхода."""
    at, soft = checks.backup_field, checks.forgive

    def fail(path: str):
        bad(Msg("err.backup_field", field=path))

    def arr(key: str) -> list:
        v = new.get(key, [])
        if not isinstance(v, list):
            fail(key)
        return v

    def obj(key: str) -> dict:
        v = new.get(key, {})
        if not isinstance(v, dict):
            fail(key)
        return v

    st = json.loads(json.dumps(DEFAULT_STATE))
    st["lists"], st["upstreams"] = [], []

    # списки сетей и доменов
    for i, l in enumerate(arr("lists")):
        f = f"lists[{i}]"
        if not isinstance(l, dict):
            fail(f)
        d = at(f, lambda: checks.list_fields({k: l.get(k) for k in ("kind", "source", "name")}))
        st["lists"].append({"id": at(f, lambda: checks.list_id(st, l.get("id"), d)), **d})

    # выходы: сначала все, потом резервные выходы (могут ссылаться друг на друга)
    raw_ups = arr("upstreams")
    for i, u in enumerate(raw_ups):
        f = f"upstreams[{i}]"
        if not isinstance(u, dict):
            fail(f)
        uid = at(f, lambda: checks.exit_id(st, u.get("id")))
        num = at(f + ".num", lambda: checks.exit_num(st, u.get("num")))
        pc = at(f + ".config", lambda: checks.exit_config(u.get("config")))
        e = {"id": uid, "name": at(f + ".name", lambda: checks.name(u.get("name"))), "num": num, "config": pc.raw,
             "enabled": at(f + ".enabled", lambda: checks.flag(u.get("enabled"), True)),
             "fallback": "direct", "created": u.get("created") if checks.number(u.get("created")) else None,
             "quota": soft(lambda: checks.quota(u.get("quota")), None), "quota_action": "notify",
             "quota_hit": checks.month(u.get("quota_hit")), "quota_warned": checks.month(u.get("quota_warned"))}
        for k in ("rate_down", "rate_up"):
            if u.get(k) not in (None, "") and (v := at(f"{f}.{k}", lambda: checks.rate(u[k]))):
                e[k] = v
        if "group_preference" in u:
            preference = at(f + ".group_preference", lambda: checks.group_preference(u["group_preference"]))
            if preference != "normal":
                e["group_preference"] = preference
        if u.get("pool_access") is not None:
            e["pool_access"] = at(f + ".pool_access", lambda: checks.pool_access(u["pool_access"]))
        if "quic" in u and soft(lambda: checks.quic(u["quic"]), False) and pc.kind == "socks5":
            e["quic"] = True
        # свой список сайтов выхода (окно выхода): только если это список доменов из этой же
        # копии и он ещё не принадлежит другому выходу
        own = u.get("own_list")
        ol = Store.lst(st, own) if isinstance(own, str) else None
        if ol and ol["kind"] == "domains" and not any(x.get("own_list") == own for x in st["upstreams"]):
            e["own_list"] = own
        st["upstreams"].append(e)
    for i, u in enumerate(raw_ups):
        st["upstreams"][i]["fallback"] = at(f"upstreams[{i}].fallback", lambda: checks.fallback(
            st, u["id"], u.get("fallback") or "direct", loops_ok=True))
    for u in st["upstreams"]:
        # круг резервов (A → B → A) из копии, сделанной до 1.20.0: в панели его теперь не сохранить, а когда
        # все в круге лежат, клиенты остались бы без связи. Разрываем его резервом «напрямую».
        if checks.fallback_loops(st, u["id"], u["fallback"]):
            u["fallback"] = "direct"
    for i, u in enumerate(raw_ups):
        qa = u.get("quota_action") or "notify"
        if qa == "fallback":          # первые сборки 1.3.0: «как резерв»
            qa = st["upstreams"][i]["fallback"]
        st["upstreams"][i]["quota_action"] = at(f"upstreams[{i}].quota_action",
                                                lambda: checks.quota_action(st, qa, u["id"]))

    # маршрутизация
    r = obj("routing")
    st["routing"] = {"default": at("routing.default", lambda: checks.outbound(st, r.get("default", "direct"))),
                     "rules": at("routing.rules", lambda: checks.rules(st, r.get("rules", [])))}
    if r.get("balance") is not None:
        st["routing"]["balance"] = at("routing.balance", lambda: checks.balance(st, r["balance"]))
    if soft(lambda: checks.strict(r.get("strict")), None):
        st["routing"]["strict"] = True

    if "pool_access_backup" in new:
        snapshot = obj("pool_access_backup")
        scopes = snapshot.get("exits")
        if not isinstance(scopes, dict):
            fail("pool_access_backup.exits")
        clean_scopes = {}
        for uid, saved in scopes.items():
            path = f"pool_access_backup.exits.{uid}"
            u = Store.upstream(st, uid)
            if not u or (u.get("pool_access") or {}).get("scope") != "owner" or not isinstance(saved, dict) \
                    or type(saved.get("group")) is not bool:
                fail(path)
            clients = at(path + ".clients", lambda: checks.client_keys(saved.get("clients")))
            clean_scopes[uid] = {"group": saved["group"], "clients": clients}
        group = at("pool_access_backup.group_clients", lambda: checks.client_keys(snapshot.get("group_clients")))
        st["pool_access_backup"] = {"group_clients": group, "exits": clean_scopes}
    if "groups" in new:
        st["groups"] = clean_backup_groups(obj("groups"), st)
    groups = st.get("groups", {})
    if "revoked_exit_warnings" in new:
        warnings = obj("revoked_exit_warnings")
        if any(name not in groups or type(at) is not int or at <= 0 for name, at in warnings.items()):
            fail("revoked_exit_warnings")
        st["revoked_exit_warnings"] = warnings
    exit_owners = {uid: name for name, group in groups.items() for uid in group["exits"]}
    for i, u in enumerate(raw_ups):
        if "shared_groups" not in u:
            continue
        names = u["shared_groups"]
        owner = exit_owners.get(u["id"])
        if not isinstance(names, list) or any(not isinstance(n, str) or n not in groups or n == owner for n in names):
            fail(f"upstreams[{i}].shared_groups")
        if names:
            e = st["upstreams"][i]
            if not owner or (e.get("pool_access") or {}).get("scope") == "selected":
                fail(f"upstreams[{i}].shared_groups")
            e["shared_groups"] = sorted(set(names))

    # политики клиентов
    for pk, c in obj("clients").items():
        f = f"clients.{pk[:12]}"
        at(f, lambda: checks.client_key(pk))
        if not isinstance(c, dict):
            fail(f)
        st["clients"][pk] = {**at(f, lambda: checks.client_policy(st, c)), "name": str(c.get("name") or "")[:60]}
        if c.get("fixed_exit") is not None or "shared_fixed_exit" in c:
            uid = Store.fixed_exit(c)
            if not isinstance(uid, str) or not checks.ID_RE.fullmatch(uid):
                fail(f + ".fixed_exit")
            shared = "shared_fixed_exit" in c
            if shared and c["shared_fixed_exit"] != uid:
                fail(f + ".shared_fixed_exit")
            st["clients"][pk].update(Store.pin_fields(uid, shared))
            if "fixed_fallback" in c:
                st["clients"][pk]["fixed_fallback"] = at(f + ".fixed_fallback",
                                                         lambda: checks.fixed_fallback(c["fixed_fallback"]))

    # закрытые ключи клиентов
    for pk, priv in obj("keys").items():
        st["keys"][pk] = at(f"keys.{pk[:12]}", lambda: checks.client_key(pk) and checks.client_key(priv))

    # сроки и лимиты
    for pk, L in obj("limits").items():
        f = f"limits.{pk[:12]}"
        at(f, lambda: checks.client_key(pk))
        if not isinstance(L, dict):
            fail(f)
        ao = L.get("auto_off")
        st["limits"][pk] = {
            "expires": soft(lambda: checks.expires(L.get("expires")), None),
            "quota": soft(lambda: checks.quota(L.get("quota")), None),
            "period": soft(lambda: checks.period(L.get("period")), "month"),
            "auto_off": ao if ao in ("exp", group_access.AUTO_OFF) or (isinstance(ao, str) and ao.startswith("quota:")
                                              and checks.quota_key(ao[6:])) else None,
            "exp_done": soft(lambda: checks.expires(L.get("exp_done")), None),
            "quota_done": checks.quota_key(L.get("quota_done")),
            "exp_warned": soft(lambda: checks.expires(L.get("exp_warned")), None),
            "quota_warned": checks.quota_key(L.get("quota_warned"))}
        for k in ("rate_down", "rate_up"):
            if v := at(f"{f}.{k}", lambda: checks.rate(L.get(k))):
                st["limits"][pk][k] = v

    # свой адрес сервера в конфиге клиента (#37); адреса, которых нет у этого сервера, снимает restore_state
    for pk, h in obj("chost").items():
        st["chost"][pk] = at(f"chost.{pk[:12]}", lambda: checks.client_key(pk) and checks.host_text(h))

    # свои I1–I5 клиентов
    for pk, e in obj("cps").items():
        f = f"cps.{pk[:12]}"
        at(f, lambda: checks.client_key(pk))
        if not isinstance(e, dict):
            fail(f)
        p = e.get("preset")
        p = cps.RENAMED.get(p, p) if isinstance(p, str) else p      # прежние имена шаблонов
        entry = at(f, lambda: checks.cps_entry(p, e.get("values")))
        if entry is None:              # «как на сервере» — это отсутствие записи: в копии её не бывает
            fail(f)
        st["cps"][pk] = entry

    # личные ссылки
    for tok, sh in obj("shares").items():
        if not checks.TOKEN_RE.match(tok) or not isinstance(sh, dict):
            fail("shares")
        st["shares"][tok] = {"pk": at("shares", lambda: checks.client_key(sh.get("pk"))),
                             "created": sh.get("created") if checks.number(sh.get("created")) else None}

    # настройки: только известные поля. Адрес сервера, второй адрес, адрес для клиентов и название сервера во
    # вкладке — этого сервера, а не из копии (restore_state), поэтому из копии не берутся
    s, out = obj("settings"), st["settings"]
    if "list_update_hours" in s:
        out["list_update_hours"] = at("settings.list_update_hours",
                                      lambda: checks.list_update_hours(s["list_update_hours"]))
    if "group_exit_days" in s:
        out["group_exit_days"] = at("settings.group_exit_days", lambda: checks.group_exit_days(s["group_exit_days"]))
    if v := soft(lambda: checks.on_stop(s.get("on_stop")), None):
        out["on_stop"] = v
    if s.get("shaping") is not None and (v := at("settings.shaping", lambda: checks.shaping_limits(s["shaping"]))):
        out["shaping"] = v
    if s.get("client_dns") is not None:
        # IPv6 DNS из копий до 1.6.0 не берём: в туннеле только IPv4
        out["client_dns"] = at("settings.client_dns", lambda: users.check_client_dns(s["client_dns"], old_v6=True))
    if dns := {pk: at(f"client_dns.{pk}", lambda: users.check_client_dns(value, old_v6=True))
               for pk, value in obj("client_dns").items() if pk in st["keys"]}:
        st["client_dns"] = dns
    for k in ("panel_dns", "dom_filter", "light_stats"):
        if (v := soft(lambda: users.check_flag(s.get(k)), None)) is not None:
            out[k] = v
    if v := soft(lambda: users.check_dns_enc(s.get("panel_dns_enc")), None):
        out["panel_dns_enc"] = v
    if out.get("panel_dns") and "panel_dns_enc" not in out:
        out["panel_dns_enc"] = Store.missing_dns_enc(new)     # как при запуске (Store._upgrade): по выпуску копии
    if s.get("client_mtu") not in (None, ""):
        out["client_mtu"] = at("settings.client_mtu", lambda: users.check_mtu(s["client_mtu"]))
    if s.get("client_keepalive") not in (None, "") and \
            (v := at("settings.client_keepalive", lambda: users.check_keepalive(s["client_keepalive"]))):
        out["client_keepalive"] = v
    tg = s.get("telegram")
    if tg is not None:
        if not isinstance(tg, dict):
            fail("settings.telegram")
        out["telegram"] = at("settings.telegram", lambda: checks.telegram(st, notify.defaults(), tg, backup=True),
                             sub=("via",))
    if "telegram_bindings" in new:
        st["telegram_bindings"] = _clean_telegram_bindings(new["telegram_bindings"], st)
    if "telegram_schedule" in new:
        st["telegram_schedule"] = clean_schedule(new["telegram_schedule"])
    Store.drop_auto_comments_once(st, new)    # копия до 1.21.0: правила из окна выхода с его именем
    Store.client_bot_once(st, new)            # копия до 1.22.0: бот только для уведомлений — без приглашений
    Store.bot_switch_once(st, new)            # копия до 1.23.0: бот без уведомлений, но с управлением — включён
    return st


def clean_server_files(srv: dict, kind: str) -> tuple[awgserver.ServerConf, dict[str, str]]:
    """Файлы сервера из резервной копии → проверенный конфиг и служебные файлы."""
    files = srv.get("files")
    if not isinstance(files, dict):
        bad("err.backup_format")
    conf = files.get(srv.get("conf") or "")
    if not isinstance(conf, str):
        bad("err.backup_format")
    sc = awgserver.parse(conf)
    if not awgconf.KEY_RE.match(sc.get("PrivateKey")) or not sc.network:
        bad("err.backup_format")
    if not awgserver.foreign_ok(conf, sc):
        bad(Msg("err.backup_field", field="server.conf"))
    for p in sc.peers:
        if not awgconf.KEY_RE.match(p.public_key) or (p.psk and not awgconf.KEY_RE.match(p.psk)):
            bad(Msg("err.backup_field", field="server.peers"))
    awgserver.safe_hooks(sc, kind == "host")
    out = {}
    for name in ("wireguard_psk.key", "wireguard_server_public_key.key"):
        text = files.get(name)
        if text is None:
            continue
        if not isinstance(text, str) or not awgconf.KEY_RE.match(text.strip()):
            bad(Msg("err.backup_field", field=f"server.{name}"))
        out[name] = text.strip() + "\n"
    if isinstance(files.get("clientsTable"), str):
        out["clientsTable"] = awgserver.render_clients_table(
            awgserver.parse_clients_table(files["clientsTable"]))
    return sc, out


def backup_sharing_groups(backup: dict) -> set[str]:
    groups = set(backup.get("revoked_exit_warnings", ()))
    exit_ids = {policy["shared_fixed_exit"] for policy in backup["clients"].values() if policy.get("shared_fixed_exit")}
    for u in backup["upstreams"]:
        if names := u.get("shared_groups"):
            groups.update(names)
            exit_ids.add(u["id"])
    groups.update(name for name, group in backup.get("groups", {}).items()
                  if exit_ids.intersection(group["exits"])
                  or any(backup["clients"].get(pk, {}).get("shared_fixed_exit") for pk in group["clients"]))
    return groups


@app.post("/api/restore")
def restore_backup(req):
    body = req.json(BACKUP_BODY)
    b = body.get("backup")
    if not isinstance(b, dict) or b.get("format") not in (BACKUP_FORMAT, SHARED_EXIT_BACKUP_FORMAT) \
            or not isinstance(b.get("state"), dict):
        bad("err.backup_format")
    if not all(k in b["state"] for k in ("routing", "upstreams", "lists", "settings")):
        bad("err.backup_format")
    new = clean_backup_state(b["state"])
    srv = b.get("server") if body.get("server") else None
    t = engine.target
    sc = None
    srv_files: dict[str, str] = {}
    if srv:
        if not isinstance(srv, dict):
            bad("err.backup_format")
        if not t or not t.exists:
            bad("srv.no_server")
        if srv.get("kind") != t.kind:
            bad("err.backup_kind")
        sc, srv_files = clean_server_files(srv, t.kind)

    restarted = False
    share_groups = backup_sharing_groups(new)
    def restore(st):
        overlapping = sorted(share_groups & st.get("panel_accounts", {}).keys())
        if overlapping and body.get("confirmed_sharing_groups") != overlapping:
            bad("err.backup_sharing_groups_changed", 409)
        restore_state(st, new, keep_live_group_pauses=sc is None)

    with engine.lock:
        store.mutate(restore)
        engine.traffic.replace(b.get("traffic") or {})
        if sc is not None:
            cur = engine.srv.load(t)[0] if t.read_file(t.conf_path) else None
            if t.kind != "host" and cur is not None:
                sc.set("ListenPort", str(cur.port))   # порт контейнера задан Docker'ом
            awgserver.upgrade_i1(sc)                  # старый I1 AmneziaVPN в копии
            t.write_file(t.conf_path, sc.render())
            for name, text in srv_files.items():
                t.write_file(f"{t.dir}/{name}", text, 0o644 if name == "clientsTable" else 0o600)
            if isinstance(t, system.HostTarget):
                system.open_firewall_udp(t, sc.port)
            t.restart()
            restarted = True
    if restarted:
        engine.event("warn", Msg("ev.restored_server"))
    else:
        engine.event("info", Msg("ev.restored"))
    engine.applied_hash = None
    engine.trigger()
    from . import telegram

    telegram.bot.wake.set()
    threading.Thread(target=lambda: engine.refresh_lists(False), daemon=True).start()
    return {"ok": True, "restarted": restarted}

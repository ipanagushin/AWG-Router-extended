"""Подключение администраторов и уведомления с правами группы."""
from __future__ import annotations

import hashlib
import heapq
import itertools
import logging
import queue
import secrets
import threading
import time

from . import notify
from .checks import bad, flag
from .store import Store

log = logging.getLogger("awgr.telegram.groups")
LINK_PREFIX = "admin_"
LINK_TTL = 600
CLIENT_EVENTS = {
    "ev.client_expiring": "client_expiring",
    "ev.client_expired": "client_expired",
    "ev.client_quota_warn": "client_quota_warn",
    "ev.client_quota": "client_quota",
    "ev.client_quota_reset": "client_quota_reset",
    "ev.client_first": "client_first",
}
PREFERENCES = {key: key != "client_first" for key in CLIENT_EVENTS.values()} | {
    "exit": True, "balance": False, "login": True, "monthly": False,
}
BAD_EXIT = {"slow", "lossy", "unavailable"}


def bot_id(cfg: dict) -> str:
    return cfg["token"].partition(":")[0]


def enabled(cfg: dict, key: str | None = None) -> bool:
    if not (cfg["enabled"] and cfg["token"]):
        return False
    if key in CLIENT_EVENTS.values():
        return bool(cfg["group_events"]["clients"] and cfg["clients"])
    return cfg["group_events"].get(key, True)


def _record(st: dict, account: str) -> dict:
    return st.get("telegram_groups", {}).get(account, {})


def _pref(st: dict, account: str, key: str) -> bool:
    return _record(st, account).get("events", {}).get(key, PREFERENCES[key])


def binding(st: dict, account: str, cfg: dict) -> str | None:
    owner = st.get("panel_accounts", {}).get(account, {})
    link = _record(st, account).get("link") or {}
    if owner.get("enabled") and link.get("generation") == owner.get("generation") and link.get("bot") == bot_id(cfg):
        return link.get("chat")
    return None


def known_chat(st: dict, chat: str, cfg: dict) -> bool:
    return any(link.get("chat") == chat and link.get("bot") == bot_id(cfg)
               for group in st.get("telegram_groups", {}).values() if (link := group.get("link")))


def client_allowed(st: dict, pk: str, key: str, cfg: dict) -> bool:
    account = st.get("client_owners", {}).get(pk)
    if account is None:
        # Системные клиенты остаются в текущей схеме напоминаний.
        return key != "client_first"
    return bool(enabled(cfg, key) and st.get("panel_accounts", {}).get(account, {}).get("enabled")
                and _pref(st, account, key))


def view(st: dict, account: str, username: str | None) -> dict:
    cfg = notify.cfg_of(st)
    return {"enabled": enabled(cfg), "available": bool(username), "linked": bool(binding(st, account, cfg)),
            "bot_url": f"https://t.me/{username}" if username else None,
            "events": {key: {"on": _pref(st, account, key), "locked": not enabled(cfg, key)}
                       for key in PREFERENCES}}


def _active(st: dict, account: str, generation: str) -> dict:
    record = st.get("panel_accounts", {}).get(account, {})
    if not record.get("enabled") or record.get("generation") != generation:
        bad("auth", 401)
    return st.setdefault("telegram_groups", {}).setdefault(account, {})


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def invite(store: Store, account: str, generation: str, username: str, expected_bot: str) -> str:
    token = LINK_PREFIX + secrets.token_urlsafe(24)
    now = time.time()
    def save(st):
        record = _active(st, account, generation)
        cfg = notify.cfg_of(st)
        if not enabled(cfg) or bot_id(cfg) != expected_bot:
            bad("err.tg_group_disabled", 409)
        record["invite"] = {"hash": _digest(token), "until": now + LINK_TTL, "bot": expected_bot,
                            "generation": generation}
    store.mutate(save)
    return f"https://t.me/{username}?start={token}"


def consume(store: Store, token: str, chat: str, telegram_token: str, lang: str) -> bool:
    if not chat.isascii() or not chat.isdecimal() or len(token) != len(LINK_PREFIX) + 32:
        return False
    digest, now = _digest(token), time.time()
    def save(st):
        cfg = notify.cfg_of(st)
        if not enabled(cfg) or cfg["token"] != telegram_token:
            return False
        current_bot = bot_id(cfg)
        for account, record in st.get("telegram_groups", {}).items():
            invite = record.get("invite") or {}
            if not secrets.compare_digest(invite.get("hash", ""), digest):
                continue
            owner = st.get("panel_accounts", {}).get(account, {})
            if (invite["until"] <= now or invite["bot"] != current_bot or not owner.get("enabled")
                    or owner.get("generation") != invite["generation"]):
                return False
            if any(name != account and binding(st, name, cfg) == chat for name in st["telegram_groups"]):
                return False
            record["link"] = {"chat": chat, "bot": current_bot, "lang": lang, "id": secrets.token_hex(12),
                              "generation": owner["generation"]}
            record.pop("invite")
            return True
        return False
    # Чужие или истёкшие токены не требуют записи файла состояния.
    if not store.peek(lambda st: any((group.get("invite") or {}).get("hash") == digest
                                     for group in st.get("telegram_groups", {}).values())):
        return False
    return store.mutate(save)


def unlink(store: Store, account: str, generation: str) -> None:
    def save(st):
        record = _active(st, account, generation)
        record.pop("link", None)
        record.pop("invite", None)
    store.mutate(save)


def set_preferences(store: Store, account: str, generation: str, values: dict) -> None:
    if not isinstance(values, dict) or not values.keys() <= PREFERENCES.keys():
        bad("err.bad_value")
    values = {key: flag(value) for key, value in values.items()}
    def save(st):
        record = _active(st, account, generation)
        cfg = notify.cfg_of(st)
        if not binding(st, account, cfg):
            bad("err.tg_link_required", 409)
        if any(not enabled(cfg, key) for key in values):
            bad("err.tg_group_disabled", 409)
        record.setdefault("events", {}).update(values)
    store.mutate(save)


def group_ranking(st, traffic, month):
    totals = {name: [0, 0] for name, account in st.get("panel_accounts", {}).items() if account.get("enabled")}
    for pk, owner in st.get("client_owners", {}).items():
        if owner in totals:
            up, down = traffic.month(pk, month)
            totals[owner][0] += up
            totals[owner][1] += down
    return sorted(((name, values) for name, values in totals.items() if sum(values)),
                  key=lambda row: (-sum(row[1]), row[0].casefold(), row[0]))


def own_rank(st, traffic, month, account):
    rows = group_ranking(st, traffic, month)
    for rank, (name, values) in enumerate(rows, 1):
        if name == account:
            return rank, len(rows), sum(values)
    return None


def month_data(st: dict, traffic, account: str, month: str, lang: str, *, client: str | None = None) -> dict:
    keys = (pk for pk, owner in st.get("client_owners", {}).items()
            if owner == account and (client is None or pk == client))
    total, by_out, has_data = traffic.scoped_month(keys, month)
    tx = notify.TEXTS.get(lang) or notify.TEXTS["en"]
    names = {u["id"]: u["name"] for u in st["upstreams"] if account in Store.full_exit_groups(u)}
    names["direct"] = tx["monthly_direct"]
    ranked = sorted(((uid, values) for uid, values in by_out.items() if sum(values)), key=lambda row: -sum(row[1]))
    visible = [(uid, values) for uid, values in ranked if uid in names][:8]
    shown = {uid for uid, _ in visible}
    remaining = [sum(v[i] for uid, v in ranked if uid not in shown) for i in (0, 1)]
    routes = [(names[uid], values) for uid, values in visible]
    if any(remaining):
        routes.append((notify.group_text(lang, "monthly_other"), remaining))
    return {"total": total, "routes": routes, "has_data": has_data}


def month_pair(values, lang: str) -> str:
    from .tgbot import fmt_size
    return f"↓ {fmt_size(values[1], lang)} ↑ {fmt_size(values[0], lang)}"


def month_lines(data: dict, lang: str, *, totals: bool = True) -> list[str]:
    tx = notify.TEXTS.get(lang) or notify.TEXTS["en"]
    if not data["has_data"]:
        return [notify.group_text(lang, "monthly_empty")]
    lines = [f"{tx['monthly_total']}: {month_pair(data['total'], lang)}"] if totals else []
    if data["routes"]:
        lines += ["", tx["monthly_exits"]]
        lines += [f"• {name} · {month_pair(values, lang)}" for name, values in data["routes"]]
    return lines


def month_text(st: dict, traffic, account: str, month: str, lang: str, *, empty: bool = True) -> str | None:
    data = month_data(st, traffic, account, month, lang)
    if not data["has_data"] and not empty:
        return None
    tx = notify.TEXTS.get(lang) or notify.TEXTS["en"]
    title = tx["monthly"].format(month=notify.month_title(month, lang))
    lines = [title, *month_lines(data, lang)]
    return "\n".join(lines)


class GroupNotifications:
    def __init__(self, store, engine, notifier):
        self.store, self.engine, self.notifier = store, engine, notifier
        self.events = queue.Queue(maxsize=1000)
        self.exit_states = {}
        self.retries = []
        self.sequence = itertools.count()

    def start(self) -> None:
        threading.Thread(target=self._loop, name="telegram-groups", daemon=True).start()

    def _enqueue(self, kind: str, subject, audience: list[str], st: dict) -> bool:
        cfg = notify.cfg_of(st)
        if not enabled(cfg, kind):
            return False
        for account in audience:
            if binding(st, account, cfg) and _pref(st, account, kind):
                link_id = _record(st, account)["link"]["id"]
                try:
                    self.events.put_nowait((time.time(), kind, subject, account, link_id))
                except queue.Full:
                    log.warning("group Telegram notifications queue is full")
                    return False
        return True

    def client_event(self, key: str, params: dict) -> None:
        kind, pk = CLIENT_EVENTS.get(key), params.get("pk")
        if not (kind and pk):
            return
        st = self.store.snapshot()
        if account := st.get("client_owners", {}).get(pk):
            self._enqueue(kind, params, [account], st)

    def login_event(self, account: str, generation: str, ip: str) -> None:
        def enqueue(st):
            if st.get("panel_accounts", {}).get(account, {}).get("generation") == generation:
                self._enqueue("login", ip, [account], st)

        self.store.peek(enqueue)

    def monthly_event(self, st: dict, month: str) -> None:
        self._enqueue("monthly", month, sorted(st.get("telegram_groups", {})), st)

    def exit_quota_event(self, key: str, params: dict) -> None:
        st = self.store.snapshot()
        if u := Store.upstream(st, params.get("uid")):
            self._exit_event(st, u, key, params.get("gb"))

    def _exit_event(self, st: dict, u: dict, state: str, quota=None) -> None:
        subject = u["id"], u.get("owner"), state, quota
        self._enqueue("exit", subject, sorted(Store.full_exit_groups(u)), st)

    def _waiting_for_probe(self, uid: str) -> bool:
        health = self.engine.health.get(uid)
        if self.engine.node_health.get("hold") or health is None:
            return True
        if health.get("state") in ("down", "error", "stale") or health.get("path_down"):
            return False
        return bool(health.get("group_probe_stale") or health.get("condition") == "checking")

    def exit_status(self, st: dict) -> None:
        from .api.state import _pool_exit_status
        if self.engine.node_health.get("hold"):
            return
        cfg = notify.cfg_of(st)
        states = {}
        for u in st["upstreams"]:
            uid = u["id"]
            if not u.get("enabled", True) or not enabled(cfg, "exit"):
                continue
            state = "checking" if self._waiting_for_probe(uid) else _pool_exit_status(st, u, ())
            for account in sorted(Store.full_exit_groups(u)):
                if not binding(st, account, cfg) or not _pref(st, account, "exit"):
                    continue
                link = _record(st, account)["link"]["id"]
                key = uid, u.get("owner"), account, link
                old = self.exit_states.get(key)
                if state == "checking":
                    if old:
                        states[key] = old
                    continue
                if old != state and (state in BAD_EXIT or old in BAD_EXIT):
                    subject = uid, u.get("owner"), state, None
                    if not self._enqueue("exit", subject, [account], st):
                        if old:
                            states[key] = old
                        continue
                states[key] = state
        self.exit_states = states

    def balance(self, rows: list[dict]) -> None:
        if rows:
            st = self.store.snapshot()
            audience = {r.get("group") for r in rows} | {r.get(side + "_owner") for r in rows for side in ("from", "to")}
            self._enqueue("balance", rows, sorted(name for name in audience if name), st)

    def _message(self, st: dict, kind: str, subject, account: str, lang: str) -> str | None:
        if kind == "login":
            return notify.render(lang, "login_ok", ip=subject)
        if kind == "monthly":
            return month_text(st, self.engine.traffic, account, subject, lang, empty=False)
        if kind in CLIENT_EVENTS.values():
            pk = subject["pk"]
            if st.get("client_owners", {}).get(pk) == account and any(c["public_key"] == pk for c in self.engine.clients):
                params = {k: v for k, v in subject.items() if k != "pk"}
                return notify.render(lang, kind, self.notifier.host_fn(st), **params)
            return None
        if kind == "exit":
            uid, owner, state, quota = subject
            u = Store.upstream(st, uid)
            if not u or u.get("owner") != owner or account not in Store.full_exit_groups(u):
                return None
            if quota is not None:
                return notify.render(lang, state, name=u["name"], gb=quota)
            from .api.state import _pool_exit_status

            # Пока идёт проверка, последнее подтверждённое состояние остаётся актуальным.
            current = _pool_exit_status(st, u, ()) if uid in self.engine.health else "checking"
            if not u.get("enabled", True) or current not in (state, "checking"):
                return None
            usable = sum(account in Store.full_exit_groups(x) and _pool_exit_status(st, x, ()) in
                         ("available", "slow", "lossy") for x in st["upstreams"])
            return notify.group_text(lang, "exit_" + state, name=u["name"], count=usable)
        from .api.state import _group_journal_row
        owners = st.get("client_owners", {})
        exits = {u["id"]: u for u in st["upstreams"]}
        skip = set((st["routing"].get("balance") or {}).get("skip") or [])
        rows = [row for event in subject if (row := _group_journal_row(event, account, owners, exits, skip))]
        if not rows:
            return None
        return notify.balance_text(lang, rows)

    def _loop(self) -> None:
        while not self.engine.stop_ev.is_set():
            if self.retries and self.retries[0][0] <= time.monotonic():
                _, _, event = heapq.heappop(self.retries)
            else:
                try:
                    event = self.events.get(timeout=1)
                except queue.Empty:
                    continue
            try:
                self.deliver(event)
            except Exception:
                log.exception("group Telegram notification")

    def deliver(self, event) -> None:
        created, kind, subject, account, link_id = event
        if self.engine.stop_ev.is_set() or time.time() - created >= 86400:
            return
        st = self.store.snapshot()
        cfg = notify.cfg_of(st)
        chat = binding(st, account, cfg)
        if not chat or not enabled(cfg, kind) or not _pref(st, account, kind):
            return
        link = _record(st, account)["link"]
        if link["id"] != link_id:
            return
        if kind == "exit" and subject[3] is None and self._waiting_for_probe(subject[0]):
            u = Store.upstream(st, subject[0])
            if u and u.get("enabled", True) and u.get("owner") == subject[1] and account in Store.full_exit_groups(u):
                self._retry(event, 30)
            return
        lang = link.get("lang") or cfg["lang"]
        text = self._message(st, kind, subject, account, lang)
        if not text:
            return
        try:
            markup = self._buttons(kind, subject, link_id, lang) if cfg["control"] else None
            if markup:
                notify.send(cfg["token"], chat, text, cfg["via"], markup)
            else:
                notify.send(cfg["token"], chat, text, cfg["via"])
            return
        except notify.NotifyError as error:
            if not error.net:
                log.info("group Telegram notification rejected (code %s)", error.code)
                return
            self._retry(event, max(15, error.retry_after))

    def _retry(self, event, delay) -> None:
        if len(self.retries) >= self.events.maxsize:
            log.warning("group Telegram retry queue is full")
            return
        heapq.heappush(self.retries, (time.monotonic() + delay, next(self.sequence), event))

    @staticmethod
    def _buttons(kind, subject, link_id, lang):
        from . import tgbot, uitext
        from .i18n import Msg

        if kind in CLIENT_EVENTS.values():
            action, uid, label = "c", subject["pk"], tgbot.tr(lang, "b_client", False)
        elif kind == "exit":
            action, uid, label = "e", subject[0], uitext.text(lang, Msg("tg.notice_exit"))
        elif kind == "balance":
            action, uid, label = "b", "", uitext.text(lang, Msg("tg.notice_journal"))
        else:
            return None
        data = f"g:n:{action}:{link_id[:10]}:{uid}"
        return tgbot.kb([(label, data)]) if len(data.encode()) <= 64 else None

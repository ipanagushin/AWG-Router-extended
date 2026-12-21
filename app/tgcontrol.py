"""Личное меню обычного администратора в общем боте."""
from __future__ import annotations

import html
import secrets
import time

from . import notify, tgbot, tgcard, tggroups, uitext
from .exit_availability import observed_icmp
from .i18n import Msg
from .traffic import month_key, previous_month

PREFIX = "g:"
COMMANDS = {"start", "group", "menu", "status", "clients", "add", "exits", "panel", "help", "month", "top"}
CALLBACKS = {"m", "st", "cl", "c", "on", "off", "d30", "g10", "cfg", "cq", "cf", "cv",
             "sh", "dl", "dlgo", "add", "eo", "pn"}
AVAILABLE = ("available", "slow", "lossy")
MS = {"ru": "мс", "en": "ms", "zh": "毫秒", "fa": "میلی‌ثانیه"}
TEXT = {
    "ru": ("Моя группа", "Клиенты: {total} · в сети: {online}", "Доступно выходов: {up} из {total}",
           "Свой выход", "Делегированный выход", "Откройте /group, чтобы обновить меню.",
           "Откройте клиента, чтобы выдать конфиг, изменить срок или лимит."),
    "en": ("My group", "Clients: {total} · online: {online}", "Exits available: {up} of {total}",
           "Own exit", "Delegated exit", "Open /group to refresh the menu.",
           "Open a client to get its config, extend access or change its quota."),
    "zh": ("我的组", "客户端：{total} · 在线：{online}", "可用出口：{up}/{total}",
           "自有出口", "委托出口", "发送 /group 刷新菜单。",
           "打开客户端卡片以获取配置、延长访问或更改配额。"),
    "fa": ("گروه من", "کلاینت‌ها: {total} · آنلاین: {online}", "خروجی‌های در دسترس: {up} از {total}",
           "خروجی خودم", "خروجی واگذارشده", "برای تازه‌سازی منو /group را باز کنید.",
           "برای دریافت پیکربندی، تمدید دسترسی یا تغییر سهمیه، کلاینت را باز کنید."),
}


def label(lang, key, **params):
    return uitext.text(lang, Msg(key, **params))


def metric(lang, key, value):
    return f"{html.escape(label(lang, key))} · {html.escape(str(value))}"


def page_rows(items, page, action):
    limit = tgbot.PAGE
    last = max(0, (len(items) - 1) // limit)
    page = max(0, min(page, last))
    nav = []
    if page:
        nav.append(("‹", f"{action}:{page - 1}"))
    if page < last:
        nav.append(("›", f"{action}:{page + 1}"))
    return items[page * limit:(page + 1) * limit], nav


class GroupMenu(tgbot.Bot):
    """Переиспользует карточки клиентов и действия бота с операциями группы."""

    def __init__(self, account, ops):
        super().__init__(None, ops)
        self.account = account
        self._revoke = None

    def _load(self):
        return {}

    def _save(self):
        pass

    def _drop_keyboard(self, c):
        pass

    @staticmethod
    def _markup(markup):
        return {"inline_keyboard": [
            [{**b, "callback_data": PREFIX + b["callback_data"]} if "callback_data" in b else b for b in row]
            for row in markup["inline_keyboard"]
        ]} if markup else None

    def _show(self, c, text, markup, msg):
        self._revoke = self._delete_pending = None
        markup = self._markup(markup)
        if self._is_photo(msg):
            self._send(c, text, markup, panel=True)
            return
        super()._show(c, text, markup, msg)

    def _show_card(self, c, kind, png, caption, markup, msg, move=False):
        self._revoke = None
        super()._show_card(c, kind, png, caption, self._markup(markup), msg, move)

    def show_menu(self, c, msg=None, note="", move=False):
        self._revoke = None
        lang = c["lang"]
        title, clients, exits, *_ = TEXT.get(lang, TEXT["en"])
        overview = self.ops.overview()
        rows, managed = overview["clients"], overview["exits"]
        now = time.time()
        online = sum(self._online(row, now) for row in rows)
        up = sum(u["status"] in AVAILABLE for u in managed)
        caption = f"<b>{title}</b> · <code>{html.escape(self.account)}</code>"
        if note:
            caption = note + "\n\n" + caption
        markup = tgbot.kb([(tgbot.tr(lang, "b_clients"), "cl:0"), (tgbot.tr(lang, "b_add"), "add")],
                          [(tgbot.tr(lang, "b_exits"), "ex"), (tgbot.tr(lang, "b_panel"), "pn")],
                          [(tgbot.tr(lang, "b_refresh"), "m"), ("📊 " + label(lang, "tg.group_monthly"), "mo:now")],
                          [(tgbot.tr(lang, "cmd_top"), "top:now")],
                          [(tgbot.tr(lang, "scope_system"), "as_system")] if c.get("_system_available") else [])
        png = self._card(lang, "group", {"clients": len(rows), "online": online, "exits": (up, len(managed)),
                                         "bytes": overview["bytes"]})
        if png:
            try:
                self._show_card(c, "group", png, caption, markup, msg, move)
                return
            except notify.NotifyError:
                pass
        text = caption + "\n\n👥 " + clients.format(total=len(rows), online=online)
        text += "\n🌐 " + exits.format(up=up, total=len(managed))
        text += f"\n📶 {tgbot.tr(lang, 'pc_group_traffic')}: {tgbot.fmt_size(overview['bytes'], lang)}"
        self._show(c, text, markup, msg)

    show_status = show_menu

    def show_balance(self, c, msg):
        lang = c["lang"]
        rows = self.ops.balance_rows()
        text = notify.balance_text(lang, rows) if rows else label(lang, "gj.empty")
        self._show(c, html.escape(text), tgbot.kb([(tgbot.tr(lang, "b_panel"), "pn")], self._back(c)), msg)

    def cancel_action(self, c):
        self._cancel_prompt(c)
        self._revoke = self._delete_pending = None

    def _cancel_prompt(self, c):
        if self._ask and self._ask.get("msg"):
            self._delete(c, self._ask["msg"])
        self._ask = None

    @staticmethod
    def _month(period):
        current = month_key()
        return ("prev", previous_month(current)) if period == "prev" else ("now", current)

    @staticmethod
    def _month_title(lang, month):
        tx = notify.TEXTS.get(lang) or notify.TEXTS["en"]
        return "<b>" + html.escape(tx["monthly"].format(month=notify.month_title(month, lang))) + "</b>"

    def _show_month_card(self, c, msg, month, data, markup, name=None):
        lang = c["lang"]
        title = self._month_title(lang, month)
        if name:
            title += "\n<b>" + html.escape(name) + "</b>"
        if data["has_data"]:
            caption = "\n".join([title, *(html.escape(line) for line in tggroups.month_lines(data, lang, totals=False))])
            if tgbot.caption_fits(caption):
                up, down = data["total"]
                year, number = month.split("-")
                png = self._card(lang, "month", {"period": f"{number}.{year}", "volumes": (up + down, down, up)})
                if self._show_picture(c, "month", png, caption, markup, msg):
                    return
        text = "\n".join([title, *(html.escape(line) for line in tggroups.month_lines(data, lang))])
        self._show(c, text, markup, msg)

    def show_top(self, c, msg, period="now"):
        lang = c["lang"]
        period, month = self._month(period)
        rank = self.ops.rank(month)
        result = (tgbot.tr(lang, "top_rank", rank=rank[0], count=rank[1], size=tgbot.fmt_size(rank[2], lang))
                  if rank else tgbot.tr(lang, "top_empty"))
        choice = "prev" if period == "now" else "now"
        markup = tgbot.kb([(notify.group_text(lang, "monthly_" + choice), "top:" + choice),
                            (tgbot.tr(lang, "b_refresh"), "top:" + period)], self._back(c))
        self._show(c, self._month_title(lang, month) + "\n" + tgbot.tr(lang, "cmd_top") + "\n" + result, markup, msg)

    def show_month(self, c, msg=None, period="now"):
        lang = c["lang"]
        period, month = self._month(period)
        choice = "prev" if period == "now" else "now"
        buttons = [(notify.group_text(lang, "monthly_" + choice), "mo:" + choice),
                   (tgbot.tr(lang, "b_refresh"), "mo:" + period)]
        markup = tgbot.kb([(tgbot.tr(lang, "month_by_client"), f"mc:{period}:0")], buttons, self._back(c))
        self._show_month_card(c, msg, month, self.ops.month(month, lang), markup)

    def show_month_clients(self, c, msg, period, page):
        lang = c["lang"]
        period, month = self._month(period)
        ranked = sorted(self.ops.month_clients(month), key=lambda row: (-sum(row[2]), row[1].casefold(), row[0]))
        page = max(0, min(page, (len(ranked) - 1) // tgbot.PAGE))
        visible, nav = page_rows(ranked, page, "mc:" + period)
        heading = [self._month_title(lang, month), tgbot.tr(lang, "month_by_client")]
        lines, cards, clients = [], [], []
        top = sum(ranked[0][2]) if ranked else 0
        for rank, (pk, name, values) in enumerate(visible, page * tgbot.PAGE + 1):
            short = tgcard.ranking_name(name, rank)
            button = f"{short} · {name}" if short == f"#{rank}" and short != name else name
            if len(button) > 38:
                button = button[:37] + "…"
            clients.append([(button, f"md:{period}:{page}:{pk}")])
            lines.append(f"• <b>{html.escape(name)}</b> · {tggroups.month_pair(values, lang)}")
            if top:
                up, down = values
                cards.append((short, tgbot.size_parts(down, lang), tgbot.size_parts(up, lang), (up + down) / top))
        choice = "prev" if period == "now" else "now"
        periods = [(notify.group_text(lang, "monthly_" + choice), f"mc:{choice}:0"),
                   (tgbot.tr(lang, "b_refresh"), f"mc:{period}:{page}")]
        markup = tgbot.kb(*clients, nav, periods, [(tgbot.tr(lang, "month_back"), "mo:" + period)] + self._back(c))
        if cards:
            png = self._card(lang, "month-clients", {"rows": cards})
            if self._show_picture(c, "month-clients", png, "\n".join(heading), markup, msg):
                return
        self._show(c, "\n".join([*heading, "", *(lines or [tgbot.tr(lang, "month_clients_empty")])]), markup, msg)

    def show_month_client(self, c, msg, period, page, pk):
        lang = c["lang"]
        period, month = self._month(period)
        client = self._client(pk)
        data = self.ops.client_month(pk, month, lang)
        markup = tgbot.kb([(tgbot.tr(lang, "b_list"), f"mc:{period}:{page}"),
                           (tgbot.tr(lang, "b_refresh"), f"md:{period}:{page}:{pk}")], self._back(c))
        self._show_month_card(c, msg, month, data, markup, self._name(client))

    def _back_server(self, c):
        return self._back(c)

    def show_panel(self, c, msg):
        self._show(c, tgbot.tr(c["lang"], "pn_text", url=self.ops.panel()["url"]), tgbot.kb(self._back(c)), msg)

    def out_label(self, c, out, st):
        if out == "pool":
            return html.escape(uitext.text(c["lang"], Msg("pool.title")))
        return super().out_label(c, out, st)

    def show_exits(self, c, msg, note="", page=0):
        lang = c["lang"]
        exits = self.ops.exits()
        page = max(0, min(page, (len(exits) - 1) // tgbot.PAGE))
        visible, nav = page_rows(exits, page, "ex")
        rows = [[(self._exit_button(lang, u), "eo:" + u["id"])] for u in visible]
        up = sum(u["status"] in AVAILABLE for u in exits)
        summary = TEXT.get(lang, TEXT["en"])[2].format(up=up, total=len(exits))
        text = f"{tgbot.tr(lang, 'ex_title')}\n{html.escape(summary)}"
        if note:
            text += "\n" + note
        markup = tgbot.kb(*rows, nav, [(tgbot.tr(lang, "b_refresh"), f"ex:{page}")] + self._back(c))
        if exits:
            png = self._card(lang, "exits", {"up": up, "total": len(exits), "disabled": sum(not u["enabled"] for u in exits)})
            if self._show_picture(c, "exits", png, text, markup, msg):
                return
        self._show(c, text, markup, msg)

    @staticmethod
    def _exit_icon(row):
        if not row["enabled"]:
            return "⚪"
        return {"available": "🟢", "slow": "🟡", "lossy": "🟡", "checking": "🟡"}.get(row["status"], "🔴")

    def _exit_button(self, lang, row):
        name = row["name"] if len(row["name"]) <= 34 else row["name"][:33] + "…"
        marker = " ⭐" if row["primary"] else " 🔗" if not row["own"] else ""
        latency = f" · {round(row['latency'])} {MS[lang]}" if row["latency"] is not None else ""
        return f"{self._exit_icon(row)} {name}{marker}{latency}"

    def _exit_header(self, lang, row):
        scope = TEXT.get(lang, TEXT["en"])[3 if row["own"] else 4]
        key = "pool." + row["status"] if row["enabled"] else "gj.reason_exit_disabled"
        status = label(lang, key)
        if row["latency"] is not None:
            status += f" · {round(row['latency'])} {MS[lang]}"
        text = [f"{self._exit_icon(row)} <b>{html.escape(row['name'])}</b>", html.escape(f"{scope} · {status}")]
        if row["primary"]:
            text.append(tgbot.tr(lang, "eo_default"))
        return text

    def _exit(self, uid):
        row = next((u for u in self.ops.exits() if u["id"] == uid), None)
        if row is None:
            raise tgbot.BotError("gone_exit")
        return row

    def show_exit(self, c, uid, msg, note=""):
        lang = c["lang"]
        row = self._exit(uid)
        stats = self.ops.exit_stats(uid)
        header = self._exit_header(lang, row)
        lines = [*header, ""]
        caption = header.copy()
        card = {"active": stats["active"]}
        if stats["active"] is not None:
            lines.append(metric(lang, "pool.active_clients", stats["active"]))
        up, down = stats["cap"]
        unit = label(lang, "u.mbps")
        if stats["speed"] is not None:
            up_now, down_now = [bps * 8e-6 for bps in stats["speed"]]
            rates = (f"{down_now:.1f}", f"{up_now:.1f}")
            if lang == "ru":
                rates = tuple(rate.replace(".", ",") for rate in rates)
            card["speed"] = rates
            speed = f"↓ {rates[0]} ↑ {rates[1]} {unit}"
            if up and down:
                load = f"{max(up_now / up, down_now / down):.0%}"
                caption.append(metric(lang, "pool.load", load))
                speed = f"{load} · {speed}"
            lines.append(metric(lang, "pool.load", speed))
        if stats["month"] is not None:
            card["month"] = tgbot.size_parts(stats["month"], lang)
            lines.append(metric(lang, "ex.month_traffic", tgbot.fmt_size(stats["month"], lang)))
            if quota := stats["quota"]:
                left = max(0, quota - stats["month"])
                card.update(remaining=tgbot.size_parts(left, lang), quota_reached=left == 0)
                remaining = tgbot.fmt_size(left, lang)
                quota_line = metric(lang, "pool.remaining", remaining + " " + label(
                    lang, "pool.of_total", total=tgbot.fmt_size(quota, lang)))
                lines.append(quota_line)
                caption.append(quota_line)
        if up or down:
            cap = (down or "-", up or "-")
            card["cap"] = cap
            lines.append(metric(lang, "ex.exit_rate_limit", f"↓ {cap[0]} ↑ {cap[1]} {unit}"))
        toggle = "gd:" if row["enabled"] else "ge:"
        buttons = [(tgbot.tr(lang, "b_off" if row["enabled"] else "b_on"), toggle + uid)]
        if row["own"] and not row["primary"]:
            buttons.append((tgbot.tr(lang, "b_make_default"), "gp:" + uid))
        details = [("📊 " + label(lang, "quality.title"), "eq:" + uid)]
        if row["own"]:
            count = f" · {row['grants']}" if row["grants"] else ""
            details.append(("🔑 " + label(lang, "sharing.manage") + count, "ea:" + uid))
        if note:
            lines.extend(("", note))
            caption.extend(("", note))
        check = [(tgbot.tr(lang, "b_probe_one"), "pr:" + uid)] if row["enabled"] else []
        markup = tgbot.kb(details, buttons, check, self._exit_back(c))
        png = self._card(lang, "exit", card)
        if not self._show_picture(c, "exit", png, "\n".join(caption), markup, msg):
            self._show(c, "\n".join(lines).strip(), markup, msg)

    def _exit_back(self, c):
        return [(tgbot.tr(c["lang"], "b_back_exits"), "ex")] + self._back(c)

    @staticmethod
    def _probe_line(lang, protocol, pair, latency=None):
        if not pair or not pair[1]:
            return f"⚪ {protocol} · {html.escape(label(lang, 'quality.no_sample'))}"
        received, sent = pair
        icon = "🟢" if received == sent else "🟡" if received else "🔴"
        line = f"{icon} {protocol} · {received}/{sent}"
        if latency is not None:
            line += f" · {round(latency)} {MS[lang]}"
        return line

    def show_quality(self, c, uid, msg):
        lang = c["lang"]
        row = self._exit(uid)
        data = self.ops.exit_quality(uid)
        lines = self._exit_header(lang, row)
        status = data["status"]
        probes = {}
        if status in ("transport_down", "monitor_unavailable"):
            lines.append(html.escape(label(lang, "quality." + status)))
        if status not in ("disabled", "monitor_unavailable"):
            probe = data.get("probe") or {}
            icmp = observed_icmp(data.get("icmp_probe") or {})
            udp = [sum(counts) for counts in zip(*(probe.get("udp") or []))]
            probes = {"ICMP": icmp, "TLS": probe.get("tls"), "UDP": udp if data["udp_enabled"] else None}
            lines += ["", self._probe_line(lang, "ICMP", icmp),
                      self._probe_line(lang, "TLS", probes["TLS"], probe.get("latency_ms"))]
            lines.append(self._probe_line(lang, "UDP", udp) if data["udp_enabled"]
                         else "⚪ " + html.escape(label(lang, "quality.udp_off")))
            if stamp := probe.get("at"):
                lines.append(metric(lang, "quality.last_check", tgbot.fmt_ago(max(0, time.time() - stamp), lang)))
        timeline = []
        for slot in data["timeline"]:
            checks, aggregate = slot.get("checks", (0,) * 3), slot.get("aggregated", (0,) * 3)
            severity = max((i for i, (n, m) in enumerate(zip(checks, aggregate), 1) if n or m), default=0)
            timeline.append(severity)
        markup = tgbot.kb([(tgbot.tr(lang, "b_refresh"), "eq:" + uid),
                           ("‹ " + row["name"], "eo:" + uid)], self._exit_back(c))
        caption = lines.copy()
        if any(timeline):
            keys = ("quality.no_sample", "quality.timeline_normal", "quality.timeline_loss", "quality.timeline_failed")
            marks = ("⬜", "🟩", "🟨", "🟥")
            caption.extend(("", " · ".join(f"{marks[i]} {html.escape(label(lang, keys[i]))}"
                                           for i in sorted(set(timeline)))))
            lines.extend(("", metric(lang, "quality.timeline_last_hour", " ".join(marks[i] for i in timeline))))
        png = self._card(lang, "quality", {"probes": probes, "udp_enabled": data["udp_enabled"], "timeline": timeline})
        if not self._show_picture(c, "quality", png, "\n".join(caption), markup, msg):
            self._show(c, "\n".join(lines), markup, msg)

    def show_sharing(self, c, uid, msg, page=0, note=""):
        lang = c["lang"]
        row = self._exit(uid)
        data = self.ops.exit_sharing(uid)
        visible, nav = page_rows(data["groups"], page, "ea:" + uid)
        lines = ["🔑 <b>" + html.escape(label(lang, "sharing.title", name=row["name"])) + "</b>"]
        lines.append(html.escape(label(lang, "sharing.members" if data["groups"] else "sharing.no_groups")))
        if not data["can_grant"]:
            lines.append(html.escape(label(lang, "err.exit_share_unavailable")))
        if note or data["pending"]:
            lines.extend(("", note or html.escape(label(lang, "sharing.pending"))))
        rows = [[("👤 " + group + "  ·  " + label(lang, "sharing.revoke"), f"er:{uid}:{group}")] for group in visible]
        grant = [("＋ " + label(lang, "sharing.grant"), "eg:" + uid)] if data["can_grant"] else []
        self._show(c, "\n".join(lines), tgbot.kb(grant, *rows, nav, [("‹ " + row["name"], "eo:" + uid)]), msg)

    def ask_share(self, c, uid, msg):
        data = self.ops.exit_sharing(uid)
        if not data["can_grant"]:
            self.show_sharing(c, uid, msg)
            return
        lang = c["lang"]
        field = label(lang, "sharing.login")
        hint = label(lang, "sharing.hint")
        result = notify.send(c["token"], c["chat_id"], f"<b>{html.escape(field)}</b>\n\n{html.escape(hint)}",
                             c["via"], {"force_reply": True, "input_field_placeholder": field}, html=True)
        self._ask = {"kind": "share", "msg": (result or {}).get("message_id"), "t": time.time(),
                     "uid": uid, "revision": data["revision"]}

    def grant_share(self, c, group, asked):
        uid = asked["uid"]
        data = self.ops.set_exit_sharing(uid, group=group, enabled=True, expected_revision=asked["revision"])
        self._sharing_saved(c, uid, None, data)

    def confirm_revoke(self, c, uid, group, msg):
        lang = c["lang"]
        data = self.ops.exit_sharing(uid)
        impact = data["impacts"].get(group)
        if impact is None:
            self.show_sharing(c, uid, msg)
            return
        lines = ["<b>" + html.escape(label(lang, "sharing.confirm_title", group=group)) + "</b>",
                 html.escape(label(lang, "sharing.revoke_access"))]
        for key in ("auto", "block", "last"):
            if impact[key]:
                lines.append("• " + html.escape(label(lang, "sharing.impact_" + key, n=impact[key])))
        nonce = secrets.token_hex(4)
        self._show(c, "\n".join(lines), tgbot.kb([(label(lang, "sharing.revoke"), "ec:" + nonce),
                                                  (label(lang, "btn.cancel"), "ea:" + uid)]), msg)
        if self._panel_msgs:
            self._revoke = (nonce, self._panel_msgs[-1], uid, group, data["revision"], impact,
                            time.monotonic() + tgbot.ASK_TTL)

    def revoke_share(self, c, nonce, msg):
        pending = self._revoke
        if (not pending or pending[:2] != (nonce, (msg or {}).get("message_id"))
                or time.monotonic() >= pending[-1]):
            raise tgbot.BotError("stale_confirm")
        self._revoke = None
        _, _, uid, group, revision, impact, _ = pending
        data = self.ops.set_exit_sharing(uid, group=group, enabled=False, expected_revision=revision, expected_impact=impact)
        self._sharing_saved(c, uid, msg, data)

    def _sharing_saved(self, c, uid, msg, data):
        note = label(c["lang"], "sharing.saved_pending" if data["pending"] else "sharing.saved")
        self.show_sharing(c, uid, msg, note=html.escape(note))

    def on_command(self, c, cmd, arg):
        if cmd == "month":
            self._guard(c, self.show_month, None, arg)
        elif cmd == "help":
            help_text = TEXT.get(c["lang"], TEXT["en"])[6] + "\n/top — " + tgbot.tr(c["lang"], "cmd_top")
            self._show(c, help_text, tgbot.kb(self._back(c)), None)
        else:
            super().on_command(c, "menu" if cmd == "group" else cmd, arg)


class GroupControl:
    def __init__(self, resolve, operations):
        self.resolve, self.operations = resolve, operations
        self.menus = {}

    def menu_for(self, chat, sender, c):
        if not tgbot.Bot.private_sender(chat, sender):
            return None, None
        cid = str(chat["id"])
        actor = self.resolve(cid, c)
        if actor is None:
            self.menus.pop(cid, None)
            return None, None
        name, link_id, lang = actor
        key = (name, link_id, c["token"], lang)
        current = self.menus.get(cid)
        if current is None or current[0] != key:
            current = (key, GroupMenu(name, self.operations(name, cid, link_id, c["token"])))
            self.menus[cid] = current
        return current[1], {**c, "chat_id": cid, "lang": lang,
                            "_group_binding": link_id,
                            "_system_available": tgbot.admin_on(c) and tgbot.Bot.allowed(chat, c)}

    def welcome(self, chat, sender, c):
        menu, scoped = self.menu_for(chat, sender, c)
        if menu and c["control"]:
            previous = tuple(menu._panel_msgs)
            menu._guard(scoped, menu.show_menu, None, html.escape(notify.group_text(scoped["lang"], "linked")))
            return bool(menu._panel_msgs and tuple(menu._panel_msgs) != previous)
        return False

    def message(self, message, c, *, system_chat=False):
        if not c.get("control"):
            return False
        text = (message.get("text") or "").strip()
        cmd, _, arg = text.partition(" ")
        cmd = cmd.lower().split("@", 1)[0].removeprefix("/")
        if not text or text.startswith("/") and (cmd == "me" or cmd == "start" and arg):
            return False
        menu, scoped = self.menu_for(message["chat"], message.get("from") or {}, c)
        if not menu:
            return False
        asked = menu._ask
        answer = bool(asked and time.time() - asked["t"] < tgbot.ASK_TTL
                      and asked["msg"] is not None
                      and (message.get("reply_to_message") or {}).get("message_id") == asked["msg"])
        if system_chat and cmd not in {"group", "month"} and not answer:
            return False
        if message.get("date") and time.time() - notify.clock_skew - message["date"] > tgbot.OLD:
            return True
        if text.startswith("/"):
            menu.cancel_action(scoped)
            menu.on_command(scoped, cmd if cmd in COMMANDS else "help", arg.strip())
        elif answer:
            menu._ask = None
            menu._delete(scoped, asked["msg"])
            if asked["kind"] == "share":
                menu._guard(scoped, menu.grant_share, text, asked)
            else:
                menu._guard(scoped, menu.do_add, text)
        else:
            menu.cancel_action(scoped)
            menu._guard(scoped, menu.show_menu)
        return True

    def callback(self, query, c):
        msg = query.get("message") or {}
        menu, scoped = self.menu_for(msg.get("chat") or {}, query.get("from") or {}, c)
        if not menu:
            return False
        qid = query.get("id", "")
        if not c.get("control"):
            menu._toast(scoped, qid, tgbot.tr(scoped["lang"], "kbd_off", False))
            return True
        data = str(query.get("data") or "").removeprefix(PREFIX)
        op, _, arg = data.partition(":")
        if op == "n":
            action, _, tail = arg.partition(":")
            binding, sep, uid = tail.partition(":")
            if not sep or binding != scoped["_group_binding"][:10]:
                menu._toast(scoped, qid, tgbot.tr(scoped["lang"], "stale_confirm", False))
                return True
            menu._toast(scoped, qid)
            menu.cancel_action(scoped)
            if action == "c" and uid:
                menu._guard(scoped, menu.show_client, uid, None)
            elif action == "e" and uid:
                menu._guard(scoped, menu.show_quality, uid, None)
            elif action == "b" and not uid:
                menu._guard(scoped, menu.show_balance, None)
            return True
        if msg.get("message_id") not in menu._panel_msgs:
            menu._toast(scoped, qid, TEXT.get(scoped["lang"], TEXT["en"])[5])
            return True
        menu._cancel_prompt(scoped)
        if op != "ec":
            menu._revoke = None
        if op in CALLBACKS:
            menu.on_button(scoped, data, qid, msg)
        else:
            menu._toast(scoped, qid)
            menu._guard(scoped, self._group_button, menu, op, arg, msg)
        return True

    @staticmethod
    def _group_button(scoped, menu, op, arg, msg):
        uid, _, rest = arg.partition(":")
        if op == "top":
            menu.show_top(scoped, msg, arg)
        elif op == "mo":
            menu.show_month(scoped, msg, arg)
        elif op == "mc":
            menu.show_month_clients(scoped, msg, uid, int(rest or 0))
        elif op == "md":
            page, _, pk = rest.partition(":")
            menu.show_month_client(scoped, msg, uid, int(page or 0), pk)
        elif op == "ex":
            menu.show_exits(scoped, msg, page=int(uid or 0))
        elif op == "eq":
            menu.show_quality(scoped, uid, msg)
        elif op == "pr":
            menu.show_exit(scoped, uid, msg, menu.do_probe(scoped, uid))
        elif op == "ea":
            menu.show_sharing(scoped, uid, msg, page=int(rest or 0))
        elif op == "eg":
            menu.ask_share(scoped, uid, msg)
        elif op == "er":
            menu.confirm_revoke(scoped, uid, rest, msg)
        elif op == "ec":
            menu.revoke_share(scoped, uid, msg)
        elif op in ("ge", "gd", "gp"):
            menu.ops.exit_action(uid, op)
            menu.show_exit(scoped, uid, msg)

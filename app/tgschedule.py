"""Календарь рассылок Telegram и возобновление доставок после перезапуска."""
from __future__ import annotations

import base64
import binascii
import calendar
import logging
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import notify, tgcompose, tggroups
from .checks import bad

log = logging.getLogger("awgr.telegram.schedule")
UNITS = {"minutes": 60, "hours": 3600, "days": 86400, "weeks": 604800, "months": 0}
ELAPSED_UNITS = ("minutes", "hours")
MODES = {"once": None, "daily": "days", "weekly": "weeks", "monthly": "months", "interval": None}
STARTUP_DELAY = 300
PHOTO_BYTES = 2 * 1024 * 1024
PHOTOS_TOTAL = 12 * 1024 * 1024  # base64 bytes kept in scheduled jobs and in a backup
CAPTION_UNITS = 1000
MESSAGE_UNITS = 4096
SOURCE_UNITS = 16384


def _zone(name: str):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_+/-]{1,80}", name):
        bad("err.bad_value", field="timezone")
    try:
        return timezone.utc if name == "UTC" else ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        bad("err.bad_value", field="timezone")


def _schedule(anchor: str, mode: str, every, unit) -> dict:
    if not isinstance(anchor, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", anchor):
        bad("err.bad_value", field="anchor")
    try:
        start = datetime.fromisoformat(anchor)
    except ValueError:
        bad("err.bad_value", field="anchor")
    if not 1970 <= start.year <= 9900 or not isinstance(mode, str) or mode not in MODES:
        bad("err.bad_value")
    if mode == "interval":
        if type(every) is not int or not 1 <= every <= 1200 or not isinstance(unit, str) or unit not in UNITS:
            bad("err.bad_value", field="every")
    else:
        every, unit = 1, MODES[mode]
    return {"anchor": anchor, "mode": mode, "every": every, "unit": unit}


def _at(start: datetime, unit: str | None, every: int, index: int, zone) -> float:
    step = index * every
    if unit in ELAPSED_UNITS:
        return start.replace(tzinfo=zone).timestamp() + step * UNITS[unit]
    if unit == "months":
        year, month = divmod(start.year * 12 + start.month - 1 + step, 12)
        if year > 9999:
            return float("inf")
        date = start.replace(year=year, month=month + 1, day=min(start.day, calendar.monthrange(year, month + 1)[1]))
    else:
        try:
            date = start + timedelta(seconds=step * UNITS.get(unit, 0))
        except OverflowError:
            return float("inf")
    return date.replace(tzinfo=zone).timestamp()


def slots(schedule: dict, zone, now: float, cursor: int) -> tuple[tuple[int, float] | None, float | None]:
    """Последний неисполненный запуск и следующий будущий, считая от исходной даты."""
    if "at" in schedule:
        if cursor >= 0:
            return None, None
        at = schedule["at"]
        return ((0, at), None) if at <= now else (None, at)
    start = datetime.fromisoformat(schedule["anchor"])
    unit, every = schedule["unit"], schedule["every"]
    first = start.replace(tzinfo=zone).timestamp()
    if unit is None:
        return ((0, first), None) if cursor < 0 and first <= now else (None, first if cursor < 0 else None)
    local = datetime.fromtimestamp(now, zone).replace(tzinfo=None)
    if unit in ELAPSED_UNITS:
        index = int((now - first) // (UNITS[unit] * every))
    elif unit == "months":
        index = ((local.year - start.year) * 12 + local.month - start.month) // every
    else:
        index = int((local - start).total_seconds() // (UNITS[unit] * every))
    if index >= 0 and _at(start, unit, every, index, zone) > now:
        index -= 1
    index = max(index, -1)
    while _at(start, unit, every, index + 1, zone) <= now:
        index += 1
    next_at = _at(start, unit, every, max(cursor, index) + 1, zone)
    due = (index, _at(start, unit, every, index, zone)) if index > cursor else None
    return due, next_at if next_at < float("inf") else None


def _state(st: dict) -> dict:
    return st.setdefault("telegram_schedule", {})


def _message(body: dict, photo: bool) -> tuple[str, str, dict]:
    source, mode = body.get("text", ""), body.get("format", "plain")
    if not isinstance(source, str) or mode not in ("plain", "markdown"):
        bad("err.bad_value", field="text")
    try:
        if tgcompose.units(source) <= SOURCE_UNITS:
            source = source.strip()
            if mode == "markdown":
                source = source.replace("\r\n", "\n").replace("\r", "\n")
            text, entities = tgcompose.render(source, mode)
            return source, mode, {"text": text, "entities": entities, "length": tgcompose.units(text),
                                  "limit": CAPTION_UNITS if photo else MESSAGE_UNITS}
    except UnicodeEncodeError:
        pass
    bad("err.bad_value", field="text")


def preview(body: dict) -> dict:
    photo = body.get("has_photo", False)
    if type(photo) is not bool:
        bad("err.bad_value", field="photo")
    return _message(body, photo)[2]


def _content(body: dict) -> dict:
    photo = body.get("photo")
    if photo is not None:
        if not isinstance(photo, str) or not photo or len(photo) > 4 * ((PHOTO_BYTES + 2) // 3):
            bad("err.tg_photo", field="photo")
        try:
            data = base64.b64decode(photo, validate=True)
        except (ValueError, binascii.Error):
            bad("err.tg_photo", field="photo")
        png = data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR") and len(data) >= 45
        jpeg = data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")
        if not (png or jpeg) or len(data) > PHOTO_BYTES:
            bad("err.tg_photo", field="photo")
    source, mode, rendered = _message(body, bool(photo))
    if photo and rendered["length"] > rendered["limit"]:
        bad("err.tg_caption", field="text")
    if not photo and not 1 <= rendered["length"] <= rendered["limit"]:
        bad("err.tg_message_limit" if rendered["length"] else "err.bad_value", field="text")
    return {"text": source, "photo": photo, **({"format": mode} if mode != "plain" else {})}


def _audience(value):
    if value is not None and (not isinstance(value, list) or not value
                              or not all(isinstance(name, str) for name in value)):
        bad("err.bad_value", field="accounts")
    return None if value is None else list(dict.fromkeys(value))


def backup_schedule(st: dict) -> dict:
    state = st.get("telegram_schedule", {})
    return {"zone": state.get("zone", "UTC"), "campaigns": {
        cid: {key: job[key] for key in ("text", "format", "accounts", "schedule", "cursor", "photo") if key in job}
        for cid, job in state.get("campaigns", {}).items()
        if job["status"] in ("active", "paused") and "at" not in job["schedule"]
        and (job["schedule"]["mode"] != "once" or job["cursor"] < 0)
    }}


def clean_schedule(raw) -> dict:
    if not isinstance(raw, dict) or not isinstance(raw.get("campaigns"), dict):
        bad("err.backup_format")
    zone = raw.get("zone", "UTC")
    _zone(zone)
    jobs = {}
    size = 0
    for cid, job in raw["campaigns"].items():
        if not isinstance(cid, str) or not re.fullmatch(r"[a-f0-9]{24}", cid) or not isinstance(job, dict):
            bad("err.backup_format")
        schedule = job.get("schedule")
        cursor = job.get("cursor", -1)
        if not isinstance(schedule, dict) or type(cursor) is not int or not -1 <= cursor <= 6_000_000_000:
            bad("err.backup_format")
        content = _content(job)
        size += len(content["photo"] or "")
        if size > PHOTOS_TOTAL:
            bad("err.tg_photo_space", field="photo")
        jobs[cid] = {"schedule": _schedule(schedule.get("anchor"), schedule.get("mode"),
                                            schedule.get("every"), schedule.get("unit")),
                     **content, "accounts": _audience(job.get("accounts")),
                     "cursor": cursor, "status": "paused", "run": None, "last": None}
    return {"zone": zone, "campaigns": jobs}


class Target(NamedTuple):
    chat: str
    lang: str
    binding: str


def _admin_target(st: dict, cfg: dict, account: str, generations: dict | None = None) -> Target | None:
    if generations is not None and generations.get(account) != st.get("panel_accounts", {}).get(account, {}).get("generation"):
        return None
    if chat := tggroups.binding(st, account, cfg):
        link = st["telegram_groups"][account]["link"]
        return Target(chat, link.get("lang") or cfg["lang"], link["id"])
    return None


def _recipients(st: dict, cfg: dict, generations: dict | None = None) -> dict[str, Target]:
    return {account: target for account in st.get("panel_accounts", {})
            if (target := _admin_target(st, cfg, account, generations))}


def _archive_photo(job: dict) -> None:
    if photo := job.pop("photo", None):
        job["archived_photo"] = photo
        job["had_photo"] = True


class Scheduler:
    def __init__(self, store, engine, client_targets):
        self.store, self.engine, self.client_targets = store, engine, client_targets
        self._boot_pending = None

    def start(self) -> None:
        threading.Thread(target=self._loop, name="telegram-campaigns", daemon=True).start()

    def boot(self, started: float) -> None:
        self._boot_pending = started
        def save(st):
            settings = _state(st)
            cfg = notify.cfg_of(st)
            if not tggroups.enabled(cfg, "server"):
                settings["startup"] = {}
                return
            settings["startup"] = {
                kind: {"due": started + STARTUP_DELAY, "created": started, "status": "pending", "run": None}
                for kind in ("admins", "clients")
            }
        self.store.mutate(save)
        self._boot_pending = None

    def timezone(self, name: str) -> None:
        _zone(name)
        self.store.mutate(lambda st: _state(st).__setitem__("zone", name))

    def create(self, body: dict, now: float | None = None) -> str:
        return self._save_campaign(body, None, now)

    def edit(self, cid: str, body: dict, now: float | None = None) -> str:
        return self._save_campaign(body, cid, now)

    def _save_campaign(self, body: dict, existing: str | None, now: float | None) -> str:
        now = time.time() if now is None else now
        content = _content(body)
        photo = content["photo"]
        audience = _audience(body.get("accounts"))
        schedule = ({"mode": "once", "at": now} if body.get("mode") == "now" else
                    _schedule(body.get("anchor"), body.get("mode"), body.get("every"), body.get("unit")))
        cid = existing or secrets.token_hex(12)
        def save(st):
            state = _state(st)
            zone = _zone(state.get("zone", "UTC"))
            campaigns = state.setdefault("campaigns", {})
            old = campaigns.get(cid, {})
            unchanged = schedule == old.get("schedule")
            if not unchanged and "anchor" in schedule:
                if datetime.fromisoformat(schedule["anchor"]).replace(tzinfo=zone).timestamp() < now - 60:
                    bad("err.bad_value", field="anchor")
            recipients = _recipients(st, notify.cfg_of(st))
            if audience is not None and not set(audience) <= recipients.keys() or "at" in schedule and not recipients:
                bad("err.bad_value", field="accounts")
            generations = None if audience is None else {
                name: st["panel_accounts"][name]["generation"] for name in audience
            }
            if existing is not None:
                if not old:
                    bad("err.not_found", 404)
                if (old["status"] not in ("active", "paused") or old["run"]
                        or old["status"] == "paused" and "at" in schedule
                        or body.get("revision") != old.get("revision", cid)):
                    bad("err.tg_campaign_changed", 409)
            used = len(photo or "") + sum(len(job.get("photo") or "")
                                          for key, job in campaigns.items() if key != cid)
            if used > PHOTOS_TOTAL:
                bad("err.tg_photo_space", field="photo")
            # История уступает место новым вложениям, начиная со старых рассылок.
            for job in reversed(list(campaigns.values())):
                size = len(job.get("archived_photo") or "")
                if size + used > PHOTOS_TOTAL:
                    job.pop("archived_photo", None)
                else:
                    used += size
            campaigns[cid] = {**content, "accounts": audience, "revision": secrets.token_hex(12),
                              "generations": generations, "schedule": schedule,
                              "cursor": old["cursor"] if unchanged else -1,
                              "status": old.get("status", "active"), "run": None, "last": old.get("last")}
        self.store.mutate(save)
        return cid

    def draft(self, cid: str) -> dict:
        job = self.store.snapshot().get("telegram_schedule", {}).get("campaigns", {}).get(cid)
        if not job:
            bad("err.not_found", 404)
        return {key: job[key] for key in ("text", "accounts", "schedule", "status")} | {
            "format": job.get("format", "plain"), "revision": job.get("revision", cid),
            "photo": job.get("photo") or job.get("archived_photo"), "had_photo": job.get("had_photo", False)}

    def cancel(self, kind: str, key: str) -> None:
        if kind not in ("campaigns", "startup"):
            bad("err.not_found", 404)
        def save(st):
            job = _state(st).get(kind, {}).get(key)
            if not job:
                bad("err.not_found", 404)
            if job["status"] in ("active", "pending", "paused"):
                job.update(status="cancelled", run=None)
                _archive_photo(job)
        self.store.mutate(save)

    def resume(self, key: str) -> None:
        def save(st):
            job = _state(st).get("campaigns", {}).get(key)
            if not job or job["status"] != "paused":
                bad("err.not_found", 404)
            targets = _recipients(st, notify.cfg_of(st))
            accounts = job["accounts"]
            if not targets or accounts is not None and not set(accounts) <= targets.keys():
                bad("err.tg_resume_accounts", field="accounts")
            job["generations"] = None if accounts is None else {
                name: st["panel_accounts"][name]["generation"] for name in accounts
            }
            job["status"] = "active"
            job["revision"] = secrets.token_hex(12)
        self.store.mutate(save)

    def view(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        st = self.store.snapshot()
        state = st.get("telegram_schedule", {})
        name = state.get("zone", "UTC")
        zone = _zone(name)
        cfg = notify.cfg_of(st)
        bot_enabled = tggroups.enabled(cfg)

        def wait(job, due, *, startup=False):
            if job["status"] not in ("active", "pending"):
                return {}
            if not bot_enabled:
                return {"waiting": "bot"}
            if due is None or now < due:
                return {}
            if startup and not self.engine.telegram_vpn_ready:
                return {"waiting": "vpn"}
            run = job["run"]
            if run and run["retry"] > now:
                return {"waiting": run.get("waiting") or "network", "retry_at": run["retry"]}
            return {}

        jobs = []
        for cid, campaign in reversed(list(state.get("campaigns", {}).items())):
            next_at = None
            if campaign["status"] == "active":
                due, next_at = slots(campaign["schedule"], zone, now, campaign["cursor"])
                if due:
                    next_at = due[1]
                elif campaign["run"]:
                    next_at = campaign["run"]["due"]
            jobs.append({k: campaign[k] for k in ("text", "accounts", "schedule", "status", "last")}
                        | {"id": cid, "next": next_at, "sending": bool(campaign["run"]),
                           "has_photo": bool(campaign.get("photo") or campaign.get("archived_photo"))} | wait(campaign, next_at))
        return {"zone": name, "accounts": sorted(_recipients(st, cfg)), "campaigns": jobs,
                "startup": [{"kind": key, "status": job["status"], "due": job["due"], "last": job.get("last")}
                            | wait(job, job["due"], startup=True)
                            for key, job in state.get("startup", {}).items()]}

    def _loop(self) -> None:
        while not self.engine.stop_ev.is_set():
            try:
                more = self.tick()
            except Exception:
                log.exception("Telegram scheduler")
                more = False
            self.engine.stop_ev.wait(0.08 if more else 1)

    def tick(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        if self._boot_pending is not None:
            self.boot(self._boot_pending)
        st = self.store.snapshot()
        cfg = notify.cfg_of(st)
        if not tggroups.enabled(cfg):
            return False
        state = st.get("telegram_schedule", {})
        zone = _zone(state.get("zone", "UTC"))
        for kind in ("startup", "campaigns"):
            for key, job in state.get(kind, {}).items():
                if job["status"] not in ("active", "pending"):
                    continue
                if kind == "startup":
                    if not tggroups.enabled(cfg, "server") or key == "clients" and not cfg["clients"]:
                        self._update(kind, key, job, lambda current: current.update(status="suppressed", run=None))
                        return True
                    if now < job["due"] or not self.engine.telegram_vpn_ready:
                        continue
                    due = (0, job["due"])
                else:
                    due, _ = slots(job["schedule"], zone, now, job["cursor"])
                run = job["run"]
                # Новый срок повторяющейся рассылки заменяет недоставленный остаток прошлого.
                if run and (kind == "startup" or not due or not run["pending"]):
                    if run["retry"] <= now:
                        self._deliver(kind, key, job, run, st, cfg, now)
                        return True
                elif due:
                    accounts = (self.client_targets(st, cfg) if kind == "startup" and key == "clients"
                                else _recipients(st, cfg, job.get("generations")))
                    keys = job.get("accounts")
                    pending = sorted(accounts.keys() if keys is None else set(keys).intersection(accounts))
                    def begin(current):
                        if kind == "campaigns":
                            current["cursor"] = due[0]
                            current["revision"] = secrets.token_hex(12)
                        current["run"] = {"id": secrets.token_hex(12), "due": due[1], "pending": pending,
                                          "bindings": {name: accounts[name].binding for name in pending},
                                          "sent": 0, "failed": 0, "skipped": 0,
                                          "retry": run["retry"] if run else 0,
                                          "waiting": run.get("waiting") if run else None}
                    self._update(kind, key, job, begin)
                    return True
        return False

    def _update(self, kind: str, key: str, old: dict, fn) -> None:
        def save(st):
            current = _state(st).get(kind, {}).get(key)
            if current == old:
                fn(current)
        self.store.mutate(save)

    def _target(self, st, cfg, recipient, clients, job, run) -> Target | None:
        target = (self.client_targets(st, cfg).get(recipient) if clients
                  else _admin_target(st, cfg, recipient, job.get("generations")))
        if target and ("bindings" not in run or run["bindings"].get(recipient) == target.binding):
            return target
        return None

    def _deliver(self, kind: str, key: str, job: dict, run: dict, st: dict, cfg: dict, now: float) -> None:
        if not run["pending"]:
            def finish(current):
                current["last"] = {k: run[k] for k in ("due", "sent", "failed", "skipped")} | {"finished": now}
                current["run"] = None
                if kind == "startup" or current["schedule"]["mode"] == "once":
                    current["status"] = "done"
                    _archive_photo(current)
            self._update(kind, key, job, finish)
            return
        recipient = run["pending"][0]
        clients = kind == "startup" and key == "clients"
        target = self._target(st, cfg, recipient, clients, job, run)
        result = "skipped"
        if target:
            # Отмена, смена связи или отключение бота после выбора задания учитываются на следующем проходе.
            if not self.store.peek(lambda current: current.get("telegram_schedule", {}).get(kind, {}).get(key) == job
                                   and notify.cfg_of(current) == cfg
                                   and self._target(current, cfg, recipient, clients, job, run) == target):
                return
            text = (job["text"] if kind == "campaigns" else
                    notify.group_text(target.lang, "ready_clients" if clients else "ready_admins"))
            text, entities = tgcompose.render(text, job.get("format", "plain"))
            formatting = {"entities": entities} if entities else {}
            try:
                if photo := job.get("photo"):
                    image = base64.b64decode(photo)
                    png = image.startswith(b"\x89PNG")
                    notify.send_photo(cfg["token"], target.chat, image, text, cfg["via"],
                                      filename="broadcast.png" if png else "broadcast.jpg",
                                      ctype="image/png" if png else "image/jpeg", **formatting)
                else:
                    notify.send(cfg["token"], target.chat, text, cfg["via"], **formatting)
                result = "sent"
            except notify.NotifyError as error:
                if error.net or error.code == 401:
                    delay = max(15, error.retry_after)
                    waiting = {401: "token", 429: "rate"}.get(error.code)
                    if not waiting:
                        waiting = "route" if not error.code and cfg["via"] == "auto" else "network"
                    self._update(kind, key, job,
                                 lambda current: current["run"].update(retry=now + delay, waiting=waiting))
                    return
                result = "failed"
        def advance(current):
            current["run"]["pending"].pop(0)
            current["run"][result] += 1
        self._update(kind, key, job, advance)

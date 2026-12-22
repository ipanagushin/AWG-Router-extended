import json
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app import checks, notify, tgbot, tgcontrol, tggroups, tgschedule
from app.engine.tunnels import TunnelsMixin
from app.i18n import Msg
from app.store import Store
from app.traffic import Traffic
from app.web import HTTPError


class TelegramGroupsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "state.json")
        self.store = Store(self.path)

        def setup(st):
            st["settings"]["telegram"] = notify.defaults() | {"enabled": True, "token": "123:token"}
            st["panel_accounts"] = {name: {"enabled": True, "generation": name} for name in ("alpha", "beta")}
            st["client_owners"] = {"client-a": "alpha", "client-b": "beta"}
        self.store.mutate(setup)

    def invite(self, account):
        url = tggroups.invite(self.store, account, account, "test_bot", "123")
        return parse_qs(urlsplit(url).query)["start"][0]

    def link(self, account, chat):
        token = self.invite(account)
        self.assertTrue(tggroups.consume(self.store, token, chat, "123:token", "en"))
        return token

    def test_links_are_single_use_per_bot_and_active_account(self):
        token = self.link("alpha", "100")
        self.assertFalse(tggroups.consume(self.store, token, "999", "123:token", "en"))
        conflict = self.invite("beta")
        self.assertFalse(tggroups.consume(self.store, conflict, "100", "123:token", "en"))
        expired = self.invite("beta")
        self.assertFalse(tggroups.consume(self.store, conflict, "200", "123:token", "en"))
        self.assertFalse(tggroups.consume(self.store, expired, "200", "124:token", "en"))
        self.store.mutate(lambda st: st["telegram_groups"]["beta"]["invite"].update(until=0))
        self.assertFalse(tggroups.consume(self.store, expired, "200", "123:token", "en"))
        stale = self.invite("beta")
        self.store.mutate(lambda st: st["panel_accounts"]["beta"].update(enabled=False))
        self.assertFalse(tggroups.consume(self.store, stale, "200", "123:token", "en"))
        st = Store(self.path).snapshot()
        cfg = notify.cfg_of(st)
        self.assertEqual(tggroups.binding(st, "alpha", cfg), "100")
        self.assertIsNone(tggroups.binding(st, "alpha", cfg | {"token": "124:token"}))
        tggroups.unlink(self.store, "alpha", "alpha")
        self.assertIsNone(tggroups.binding(self.store.snapshot(), "alpha", cfg))

    def test_group_settings_and_system_client_switches(self):
        self.link("alpha", "100")
        tggroups.set_preferences(self.store, "alpha", "alpha", {"client_quota_warn": False})
        st = self.store.snapshot()
        cfg = notify.cfg_of(st)
        self.assertFalse(tggroups.client_allowed(st, "client-a", "client_quota_warn", cfg))
        self.assertTrue(tggroups.client_allowed(st, "client-b", "client_quota_warn", cfg))
        self.assertFalse(tggroups.view(st, "alpha", "test_bot")["events"]["balance"]["on"])

        for key in ("clients", "group_events"):
            override = False if key == "clients" else cfg["group_events"] | {"clients": False}
            with self.subTest(key=key):
                self.store.mutate(lambda s: s["settings"]["telegram"].update(cfg | {key: override}))
                state = self.store.snapshot()
                self.assertFalse(tggroups.client_allowed(state, "client-b", "client_quota_warn", notify.cfg_of(state)))
                self.assertTrue(tggroups.view(state, "alpha", "test_bot")["events"]["client_quota_warn"]["locked"])
                with self.assertRaises(HTTPError):
                    tggroups.set_preferences(self.store, "alpha", "alpha", {"client_quota_warn": True})

    def test_group_preferences_reject_unlinked_and_partially_locked_updates(self):
        with self.assertRaises(HTTPError):
            tggroups.set_preferences(self.store, "alpha", "alpha", {"login": False})
        self.link("alpha", "100")
        for values in ({"login": "false"}, {"unknown": True}, ["login"]):
            with self.subTest(values=values), self.assertRaises(HTTPError):
                tggroups.set_preferences(self.store, "alpha", "alpha", values)
        with self.assertRaises(HTTPError):
            tggroups.set_preferences(self.store, "alpha", "alpha", {"login": False, "monthly": True})
        view = tggroups.view(self.store.snapshot(), "alpha", "test_bot")
        self.assertEqual(view["events"]["login"], {"on": True, "locked": False})
        self.assertEqual(view["events"]["monthly"], {"on": False, "locked": True})

    def test_silencing_personal_notifications_keeps_group_delivery_without_system_chat(self):
        self.link("alpha", "100")
        self.assertFalse(notify.cfg_of(self.store.snapshot())["events"]["clients"])
        enable_none = dict.fromkeys(notify.KINDS, False)
        self.store.mutate(lambda st: st["settings"]["telegram"]["events"].update(enable_none))
        st = self.store.snapshot()
        cfg = notify.cfg_of(st)
        self.assertEqual(cfg["events"], enable_none)
        self.assertFalse(cfg["chat_id"])
        self.assertTrue(tggroups.client_allowed(st, "client-a", "client_quota_warn", cfg))
        engine = SimpleNamespace(stop_ev=threading.Event(), clients=[{"public_key": "client-a"}])
        service = tggroups.GroupNotifications(self.store, engine, SimpleNamespace(host_fn=lambda _: "test"))
        service.client_event("ev.client_quota_warn", {"pk": "client-a", "name": "Alice", "gb": 10})
        with patch.object(notify, "send") as send:
            service.deliver(service.events.get_nowait())
            self.assertEqual(send.call_args.args[1], "100")
        scheduler = self.scheduler()
        scheduler.boot(1000)
        self.assertEqual({job["kind"] for job in scheduler.view(1000)["startup"]}, {"admins", "clients"})

    def test_legacy_category_switches_are_preserved_on_first_save_and_restore(self):
        legacy = {"enabled": True, "token": "12345:" + "a" * 35, "chat_id": "42",
                  "events": {"clients": False, "exit": False, "login": False, "monthly": True}}
        self.store.mutate(lambda st: st["settings"].__setitem__("telegram", legacy))
        cfg = notify.cfg_of(self.store.snapshot())
        self.assertEqual(cfg["group_events"], {"clients": False, "exit": False, "balance": True,
                                                "login": False, "monthly": True, "server": True})
        restored = checks.telegram({}, notify.defaults(), legacy, backup=True)
        self.assertEqual(notify.cfg_of({"settings": {"telegram": restored}})["group_events"], cfg["group_events"])
        updated = checks.telegram({}, cfg, {"events": {"clients": True}})
        self.assertTrue(updated["events"]["clients"])
        self.assertEqual(updated["group_events"], cfg["group_events"])

    def test_client_admin_delivery_rechecks_ownership(self):
        self.link("alpha", "100")
        self.link("beta", "200")
        engine = SimpleNamespace(stop_ev=threading.Event(), clients=[{"public_key": "client-a"}])
        service = tggroups.GroupNotifications(self.store, engine, SimpleNamespace(host_fn=lambda _: "test"))
        params = {"pk": "client-a", "name": "Alice", "gb": 10}
        service.client_event("ev.client_quota_warn", params)
        event = service.events.get_nowait()
        self.assertEqual(event[3], "alpha")
        with patch.object(notify, "send") as send:
            service.deliver(event)
            self.assertEqual(send.call_args.args[1], "100")
            self.store.mutate(lambda st: st["client_owners"].update({"client-a": "beta"}))
            service.deliver(event)
            self.assertEqual(send.call_count, 1)

    def test_monthly_rollover_reports_only_traffic_of_recipients_clients(self):
        self.link("alpha", "100")
        self.link("beta", "200")
        self.store.mutate(lambda st: st["settings"]["telegram"]["group_events"].update(monthly=True))
        self.assertFalse(tggroups.view(self.store.snapshot(), "alpha", "test_bot")["events"]["monthly"]["on"])
        tggroups.set_preferences(self.store, "alpha", "alpha", {"monthly": True})
        self.store.mutate(lambda st: st.update(upstreams=[
            {"id": "own", "name": "My exit", "owner": "alpha"},
            {"id": "shared", "name": "Delegated exit", "owner": "beta", "shared_groups": ["alpha"]},
            {"id": "hidden", "name": "Private exit", "owner": "beta"},
        ]))
        traffic = Traffic(self.path + ".traffic")
        month = "2026-11"
        gb = 1024**3
        traffic.data = {
            "client-a": {"months": {month: [gb, 10 * gb]},
                         "by_out": {month: {"own": [0, 3 * gb], "shared": [0, 4 * gb], "hidden": [0, 2 * gb]}}},
            "client-b": {"months": {month: [gb, 90 * gb]}, "by_out": {month: {"shared": [0, 87 * gb]}}},
        }
        traffic.reported = "2026-10"
        engine = SimpleNamespace(traffic=traffic, notifier=None, stop_ev=threading.Event())
        engine.telegram_groups = service = tggroups.GroupNotifications(self.store, engine, None)
        with patch("app.engine.tunnels.month_key", return_value="2026-12"):
            TunnelsMixin._monthly_report(engine, self.store.snapshot())
            TunnelsMixin._monthly_report(engine, self.store.snapshot())
        event = service.events.get_nowait()
        self.assertEqual(traffic.reported, month)
        self.assertTrue(service.events.empty())
        with patch.object(notify, "send") as send:
            service.deliver(event)
            _, chat, report, _ = send.call_args.args
            self.assertEqual(chat, "100")
            self.assertIn("Total: ↓ 10 GB ↑ 1 GB", report)
            self.assertIn("My exit · ↓ 3 GB", report)
            self.assertIn("Delegated exit · ↓ 4 GB", report)
            self.assertIn("Other routes · ↓ 2 GB", report)
            self.assertNotIn("Private exit", report)
            self.assertNotIn("87 GB", report)
            self.store.mutate(lambda st: st["upstreams"][1].update(shared_groups=[]))
            service.deliver(event)
            self.assertNotIn("Delegated exit", send.call_args.args[2])
            self.store.mutate(lambda st: st["settings"]["telegram"]["group_events"].update(monthly=False))
            service.deliver(event)
            self.assertEqual(send.call_count, 2)

    def test_monthly_client_list_sorts_and_paginates_without_losing_period(self):
        rows = [("A" * 42 + str(n) + "=", f"Client {n}", (0, n * tgbot.GB)) for n in range(10)]
        menu = tgcontrol.GroupMenu("alpha", SimpleNamespace(month_clients=lambda _: rows))
        with (patch.object(menu, "_show") as show, patch.object(menu, "_show_picture", return_value=False) as picture,
              patch.object(tgcontrol, "month_key", return_value="2027-01")):
            menu.show_month_clients({"lang": "en"}, None, "prev", 0)
            self.assertEqual(picture.call_args.args[1], "month-clients")
            self.assertTrue(picture.call_args.args[2].startswith(b"\x89PNG"))
            text, markup = show.call_args.args[1:3]
            self.assertIn("December 2026", text)
            self.assertIn("↓ 9 GB", text)
            self.assertNotIn("Client 0", text)
            callbacks = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
            self.assertIn("mc:prev:1", callbacks)
            self.assertTrue(all(len(("g:" + cb).encode()) <= 64 for cb in callbacks))
            menu.show_month_clients({"lang": "en"}, None, "prev", 99)
            text, markup = show.call_args.args[1:3]
            self.assertIn("Client 0", text)
            callbacks = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
            self.assertIn("md:prev:1:" + rows[0][0], callbacks)

    def test_monthly_client_chart_links_names_outside_the_atlas(self):
        rows = [("local", "Клиент Москва", (0, tgbot.GB)), ("remote", "客户端🌍", (tgbot.GB, tgbot.GB))]
        menu = tgcontrol.GroupMenu("alpha", SimpleNamespace(month_clients=lambda _: rows))
        with (patch.object(menu, "_show_picture", return_value=True) as picture,
              patch.object(menu, "_card", return_value=b"png") as draw):
            menu.show_month_clients({"lang": "ru"}, None, "now", 0)
        data = draw.call_args.args[2]["rows"]
        self.assertEqual([row[0] for row in data], ["#1", "Клиент Москва"])
        self.assertEqual([row[3] for row in data], [1, .5])
        remote, local = [row[0] for row in picture.call_args.args[4]["inline_keyboard"][:2]]
        self.assertEqual(remote["text"], "#1 · 客户端🌍")
        self.assertTrue(remote["callback_data"].endswith(":remote"))
        self.assertEqual(local["text"], "Клиент Москва")

    def test_exit_quota_notification_targets_owner_and_delegated_admins(self):
        self.link("alpha", "100")
        self.link("beta", "200")
        self.store.mutate(lambda st: st["settings"]["telegram"].update(control=True))
        self.store.mutate(lambda st: st.update(upstreams=[
            {"id": "exit", "name": "Managed exit", "owner": "alpha", "shared_groups": ["beta"]},
        ]))
        engine = SimpleNamespace(stop_ev=threading.Event())
        service = tggroups.GroupNotifications(self.store, engine, None)
        emitter = SimpleNamespace(event=lambda *args, **kwargs: None, group_exit_quota_fn=service.exit_quota_event)
        notify.Notifier.engine_event(emitter, Msg("ev.upstream_quota_warn", uid="exit", name="Managed exit", gb=100))
        owner, delegate = service.events.get_nowait(), service.events.get_nowait()
        self.assertEqual((owner[3], delegate[3]), ("alpha", "beta"))
        self.store.mutate(lambda st: st["upstreams"][0].update(shared_groups=[]))
        with patch.object(notify, "send") as send:
            service.deliver(owner)
            service.deliver(delegate)
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.args[1], "100")
            self.assertIn("90%", send.call_args.args[2])
            self.assertEqual(send.call_args.args[4]["inline_keyboard"][0][0]["callback_data"],
                             f"g:n:e:{owner[4][:10]}:exit")

    def scheduler(self, ready=True):
        engine = SimpleNamespace(stop_ev=threading.Event(), telegram_vpn_ready=ready)
        return tgschedule.Scheduler(self.store, engine, lambda st, cfg: {
            "300": tgschedule.Target("300", "en", st.get("client_binding", "initial")),
        })

    def test_edit_moves_one_job_and_rejects_stale_or_running_updates(self):
        self.link("alpha", "100")
        service = self.scheduler()
        start = datetime(2026, 1, 5, 10, tzinfo=timezone.utc).timestamp()
        body = {"text": "old", "anchor": "2026-01-05T10:00", "mode": "daily", "accounts": ["alpha"]}
        cid = service.create(body, start)
        moved = body | {"text": "**new**", "format": "markdown", "anchor": "2026-01-05T11:00",
                        "revision": service.draft(cid)["revision"]}
        self.assertEqual(service.edit(cid, moved, start), cid)
        with self.assertRaises(HTTPError):
            service.edit(cid, moved, start)
        self.assertFalse(service.tick(start))
        with patch.object(notify, "send") as send:
            service.tick(start + 3600)
            with self.assertRaises(HTTPError):
                service.edit(cid, moved | {"revision": service.draft(cid)["revision"]}, start + 3600)
            service.tick(start + 3600)
            service.tick(start + 3600)
            self.assertEqual(send.call_args.args[2], "new")
            service.edit(cid, moved | {"revision": service.draft(cid)["revision"]}, start + 7200)
            self.assertFalse(service.tick(start + 7200))
        service.cancel("campaigns", cid)
        self.assertEqual(service.draft(cid)["format"], "markdown")
        self.assertFalse(service.tick(start + 86400 + 3600))

    def test_editing_restored_campaign_keeps_it_paused(self):
        self.link("alpha", "100")
        service = self.scheduler()
        body = {"text": "old", "anchor": "2026-01-05T10:00", "mode": "once"}
        cid = service.create(body, 1000)
        restored = tgschedule.clean_schedule(tgschedule.backup_schedule(self.store.snapshot()))
        self.store.mutate(lambda st: st.update(telegram_schedule=restored))
        edited = body | {"text": "new", "revision": service.draft(cid)["revision"]}
        with self.assertRaises(HTTPError):
            service.edit(cid, edited | {"mode": "now"}, 1000)
        service.edit(cid, edited, 1000)
        self.assertEqual(service.draft(cid)["status"], "paused")
        self.assertFalse(service.tick(1900000000))

    def test_group_rank_is_private_and_admin_export_is_standalone(self):
        traffic = Traffic(self.path + ".traffic")
        month = "2026-11"
        traffic.data = {"client-a": {"months": {month: [10, 20]}}, "client-b": {"months": {month: [50, 1]}}}
        st = self.store.snapshot()
        self.assertEqual(tggroups.own_rank(st, traffic, month, "alpha"), (2, 2, 30))
        bot = tgbot.Bot(self.store, SimpleNamespace(ranking=lambda mk: tggroups.group_ranking(st, traffic, mk)))
        with patch.object(tgbot, "month_key", return_value="2026-12"), patch.object(notify, "send_photo") as send:
            bot.show_top({"lang": "ru", "token": "test", "chat_id": "100", "via": "direct"}, None, "prev", export=True)
            self.assertTrue(send.call_args.args[2].startswith(b"\x89PNG"))
            caption = send.call_args.args[3]
            self.assertLess(caption.index("beta"), caption.index("alpha"))
            self.assertNotIn("markup", send.call_args.kwargs)

    def test_exit_hints_do_not_alert_or_confirm_recovery_during_a_pause(self):
        self.link("alpha", "100")
        self.store.mutate(lambda st: st.update(upstreams=[{"id": "exit", "name": "Office", "owner": "alpha"}]))
        health = {"healthy": True, "group_quality": "stable"}
        engine = SimpleNamespace(stop_ev=threading.Event(), node_health={}, health={"exit": health},
                                 _group_exit_available=lambda st, u, skip: health["healthy"])
        service = tggroups.GroupNotifications(self.store, engine, None)
        st = self.store.snapshot()
        with patch("app.api.state.engine", engine), patch.object(notify, "send") as send:
            for condition in (None, "loaded", "node_loaded", "udp_unknown", None):
                health["condition"] = condition
                service.exit_status(st)
            self.assertTrue(service.events.empty())
            health.update(healthy=False, state="stale")
            service.exit_status(st)
            engine.node_health["hold"] = True
            service.deliver(service.events.get_nowait())
            send.assert_not_called()
            engine.node_health["hold"] = False
            service.deliver(service.retries.pop()[2])
            self.assertTrue(send.call_args.args[2].startswith("🔴"))
            health.update(healthy=True, state="up", group_probe_stale=True)
            service.exit_status(st)
            health.update(group_probe_stale=False, condition="checking")
            service.exit_status(st)
            self.assertTrue(service.events.empty())
            health.update(condition="loaded")
            service.exit_status(st)
            service.deliver(service.events.get_nowait())
            self.assertTrue(send.call_args.args[2].startswith("🟢"))
            self.assertEqual(send.call_count, 2)

    def test_late_exit_subscription_and_retry_do_not_block_other_chats(self):
        self.link("alpha", "100")
        self.store.mutate(lambda st: st.update(upstreams=[
            {"id": "exit", "name": "Office", "owner": "alpha", "shared_groups": ["beta"]}]))
        engine = SimpleNamespace(stop_ev=threading.Event(), node_health={}, health={"exit": {}})
        service = tggroups.GroupNotifications(self.store, engine, None)
        with patch("app.api.state._pool_exit_status", return_value="unavailable") as status:
            service.exit_status(self.store.snapshot())
            self.link("beta", "200")
            service.exit_status(self.store.snapshot())
            service.exit_status(self.store.snapshot())
            self.assertEqual(service.events.qsize(), 2)
            status.return_value = "checking"
            service.exit_status(self.store.snapshot())
            with patch.object(notify, "send", side_effect=[notify.NotifyError("busy", net=True, retry_after=60), None]) as send:
                service.deliver(service.events.get_nowait())
                service.deliver(service.events.get_nowait())
                self.assertEqual(send.call_args.args[1], "200")
                self.assertTrue(send.call_args.args[2].startswith("🔴"))
            status.return_value = "available"
            service.exit_status(self.store.snapshot())
            with patch.object(notify, "send") as send:
                service.deliver(service.retries[0][2])
                send.assert_not_called()
                service.deliver(service.events.get_nowait())
                self.assertTrue(send.call_args.args[2].startswith("🟢"))

    def test_repeated_boot_keeps_one_pair_and_respects_readiness_and_cancel(self):
        self.link("alpha", "100")
        service = self.scheduler(ready=False)
        service.boot(1000)
        service.boot(1180)
        self.assertEqual([job["due"] for job in service.view(1300)["startup"]], [1480, 1480])
        self.assertNotIn("waiting", service.view(1300)["startup"][0])
        self.assertEqual(service.view(1500)["startup"][0]["waiting"], "vpn")
        service.cancel("startup", "clients")
        with patch.object(notify, "send") as send:
            self.assertFalse(service.tick(1500))
            service.engine.telegram_vpn_ready = True
            self.assertTrue(service.tick(1501))
            self.assertTrue(service.tick(1501))
            self.assertTrue(service.tick(1501))
            self.assertFalse(service.tick(1501))
            self.assertEqual([call.args[1] for call in send.call_args_list], ["100"])
        self.assertEqual([job["status"] for job in service.view(1501)["startup"]], ["done", "cancelled"])

    def test_catchup_uses_last_slot_and_resumes_partial_delivery(self):
        self.link("alpha", "100")
        self.link("beta", "200")
        start = datetime(2026, 1, 5, 10, tzinfo=timezone.utc).timestamp()
        service = self.scheduler()
        service.create({"text": "Reminder", "anchor": "2026-01-05T10:00", "mode": "interval",
                        "every": 2, "unit": "weeks", "accounts": None}, start - 60)
        late = start + 35 * 86400
        with patch.object(notify, "send") as send:
            self.assertTrue(service.tick(late))
            self.assertTrue(service.tick(late))
            self.store = Store(self.path)
            restarted = self.scheduler()
            self.assertTrue(restarted.tick(late))
            self.assertTrue(restarted.tick(late))
            self.assertFalse(restarted.tick(late))
            self.assertEqual([call.args[1] for call in send.call_args_list], ["100", "200"])
        result = restarted.view(late)["campaigns"][0]
        self.assertEqual(result["last"]["due"], start + 28 * 86400)
        self.assertEqual(result["next"], start + 42 * 86400)

    def test_monthly_calendar_keeps_original_day_after_short_month(self):
        schedule = tgschedule._schedule("2026-01-31T10:00", "monthly", None, None)
        feb = datetime(2026, 2, 28, 10, tzinfo=timezone.utc).timestamp()
        march = datetime(2026, 3, 31, 10, tzinfo=timezone.utc).timestamp()
        self.assertEqual(tgschedule.slots(schedule, timezone.utc, feb, 0), ((1, feb), march))

    def test_immediate_photo_uses_existing_queue_and_explains_retry(self):
        self.link("alpha", "100")
        self.link("beta", "200")
        self.store.mutate(lambda st: st["settings"]["telegram"].update(via="auto"))
        start = datetime(2026, 12, 12, 13, tzinfo=timezone.utc).timestamp()
        service = self.scheduler()
        photo = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aKioAAAAASUVORK5CYII="
        cid = service.create({"mode": "now", "text": "Notice", "photo": photo, "accounts": ["beta"]}, now=start)
        self.assertNotIn(cid, tgschedule.backup_schedule(self.store.snapshot())["campaigns"])
        self.assertEqual(service.view(start)["campaigns"][0]["next"], start)
        self.assertTrue(service.tick(start))
        with patch.object(notify, "send_photo", side_effect=notify.NotifyError("unavailable", net=True)):
            self.assertTrue(service.tick(start))
        waiting = service.view(start + 1)["campaigns"][0]
        self.assertEqual((waiting["waiting"], waiting["retry_at"]), ("route", start + 15))
        self.assertNotIn("photo", waiting)
        self.assertFalse(service.tick(start + 14))
        with patch.object(notify, "send_photo") as send:
            self.assertTrue(service.tick(start + 15))
            self.assertTrue(service.tick(start + 15))
            send.assert_called_once()
            self.assertEqual(send.call_args.args[1], "200")
            self.assertEqual(send.call_args.args[3:], ("Notice", "auto"))
            self.assertEqual(send.call_args.kwargs["ctype"], "image/png")
        self.assertNotIn("photo", self.store.snapshot()["telegram_schedule"]["campaigns"][cid])
        self.assertEqual(service.draft(cid)["photo"], photo)

    def test_copy_photo_reclaims_history_but_never_evicts_scheduled_attachments(self):
        self.link("alpha", "100")
        service = self.scheduler()
        photo = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aKioAAAAASUVORK5CYII="
        body = {"mode": "once", "anchor": "2027-01-05T10:00", "text": "notice", "photo": photo}
        with patch.object(tgschedule, "PHOTOS_TOTAL", len(photo)):
            cid = service.create(body, 1000)
            service.cancel("campaigns", cid)
            self.assertEqual(service.draft(cid)["photo"], photo)
            copy = service.create(body, 1000)
            self.assertTrue(service.draft(cid)["had_photo"])
            self.assertIsNone(service.draft(cid)["photo"])
            with self.assertRaises(HTTPError):
                service.create(body, 1000)
            self.assertEqual(service.draft(copy)["photo"], photo)
            self.assertEqual(list(tgschedule.backup_schedule(self.store.snapshot())["campaigns"]), [copy])

    def test_group_top_hides_other_groups_and_supports_previous_month(self):
        menu = tgcontrol.GroupMenu("alpha", SimpleNamespace(rank=lambda mk: (2, 5, tgbot.GB) if mk == "2026-12" else None))
        with patch.object(tgcontrol, "month_key", return_value="2027-01"), patch.object(menu, "_show") as show:
            menu.on_command({"lang": "en"}, "top", "prev")
            text, markup = show.call_args.args[1:3]
            self.assertIn("December 2026", text)
            self.assertIn("2 of 5", text)
            self.assertNotIn("topphoto", str(markup))
            self.assertIn("top:now", str(markup))
            menu.on_command({"lang": "en"}, "top", "")
            self.assertIn("No traffic", show.call_args.args[1])

    def test_campaign_validates_attachment_and_caption_before_creating_a_job(self):
        self.link("alpha", "100")
        service = self.scheduler()
        photo = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aKioAAAAASUVORK5CYII="
        for body in ({"photo": "bm90IHBob3Rv"}, {"photo": photo, "text": "👋" * 501}):
            with self.subTest(field=tuple(body)), self.assertRaises(HTTPError):
                service.create({"mode": "now", **body}, now=1000)
        self.assertEqual(service.view(1000)["campaigns"], [])

    def test_broadcast_markdown_preview_and_wire_share_the_same_utf16_entities(self):
        from tests.test_v19 import FakeTG

        self.link("alpha", "100")
        source = "👋 **Важно** и *курсив*. [Справка](https://example.com/help)\n- \x60/status\x60"
        message = {"text": source, "format": "markdown"}
        preview = tgschedule.preview(message)
        self.assertEqual(preview["text"], "👋 Важно и курсив. Справка\n• /status")
        self.assertEqual(preview["entities"][0], {"type": "bold", "offset": 3, "length": 5})
        self.assertEqual([e["type"] for e in preview["entities"]], ["bold", "italic", "text_link", "code"])
        photo = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aKioAAAAASUVORK5CYII="
        tg = FakeTG()
        with patch.object(notify, "_post", tg):
            service = self.scheduler()
            for body in (message, message | {"photo": photo}, {"text": source}):
                service.create(body | {"mode": "now"}, now=1000)
                self.assertTrue(service.tick(1000))
                self.assertTrue(service.tick(1000))
                self.assertTrue(service.tick(1000))
        (_, sent), (_, attached), (_, legacy) = tg.calls
        self.assertEqual((sent["text"], sent["entities"]), (preview["text"], preview["entities"]))
        self.assertEqual((attached["caption"], json.loads(attached["caption_entities"])),
                         (preview["text"], preview["entities"]))
        self.assertNotIn("parse_mode", sent)
        self.assertNotIn("parse_mode", attached)
        self.assertEqual(legacy["text"], source)
        self.assertNotIn("entities", legacy)

    def test_broadcast_markup_limits_and_backup_round_trip(self):
        self.link("alpha", "100")
        photo = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aKioAAAAASUVORK5CYII="
        entry = {"mode": "daily", "anchor": "2027-01-05T10:00", "format": "markdown",
                 "text": "**" + "👋" * 500 + "**", "photo": photo}
        service = self.scheduler()
        cid = service.create(entry, now=1000)
        backup = tgschedule.backup_schedule(self.store.snapshot())
        self.assertEqual(backup["campaigns"][cid]["format"], "markdown")
        restored = tgschedule.clean_schedule(backup)["campaigns"][cid]
        self.assertEqual((restored["format"], restored["text"], restored["status"]),
                         ("markdown", entry["text"], "paused"))
        with self.assertRaises(HTTPError):
            service.create(entry | {"text": "*" + "👋" * 501 + "*"}, now=1000)
        with self.assertRaises(HTTPError):
            service.create(entry | {"format": "unsupported"}, now=1000)

    def test_broadcast_markup_treats_invalid_links_and_unmatched_delimiters_as_text(self):
        source = ("# **Heading**\n"
                  "**Bold with *italic*** and **surround \x60code\x60 here**.\n"
                  r"\*literal* ~~strike~~ [bad](ftp://example.com/path) <b>raw</b> *unfinished" "\n"
                  "\x60\x60\x60py\nprint(1)\n\x60\x60\x60")
        preview = tgschedule.preview({"text": source, "format": "markdown"})
        self.assertEqual(preview["text"], ("Heading\nBold with italic and surround code here.\n"
                                          "*literal* strike [bad](ftp://example.com/path) <b>raw</b> *unfinished\n"
                                          "print(1)"))
        self.assertNotIn("text_link", {e["type"] for e in preview["entities"]})
        code = next(e for e in preview["entities"] if e["type"] == "code")
        self.assertEqual(preview["text"][code["offset"]:code["offset"] + code["length"]], "code")
        self.assertEqual(preview["entities"][-1]["language"], "py")

    def test_waiting_recurring_campaign_moves_to_latest_slot_without_resetting_retry(self):
        self.link("alpha", "100")
        start = datetime(2026, 1, 5, 10, tzinfo=timezone.utc).timestamp()
        service = self.scheduler()
        service.create({"text": "Reminder", "anchor": "2026-01-05T10:00", "mode": "interval",
                        "every": 1, "unit": "hours", "accounts": None}, start - 60)
        with patch.object(notify, "send", side_effect=notify.NotifyError("unavailable", net=True, retry_after=10800)):
            self.assertTrue(service.tick(start))
            self.assertTrue(service.tick(start))

        with patch.object(notify, "send") as send:
            self.assertTrue(service.tick(start + 7200))
            self.assertFalse(service.tick(start + 7201))
            send.assert_not_called()
            late = start + 10801
            for _ in range(3):
                self.assertTrue(service.tick(late))
            self.assertFalse(service.tick(late))
            send.assert_called_once()

        job = service.view(late)["campaigns"][0]
        self.assertEqual(job["last"]["due"], start + 10800)
        self.assertEqual(job["next"], start + 14400)

    def test_partial_recurring_campaign_does_not_send_two_messages_after_a_missed_slot(self):
        self.link("alpha", "100")
        self.link("beta", "200")
        start = datetime(2026, 1, 5, 10, tzinfo=timezone.utc).timestamp()
        service = self.scheduler()
        service.create({"text": "Reminder", "anchor": "2026-01-05T10:00", "mode": "weekly",
                        "accounts": None}, start - 60)
        with patch.object(notify, "send", side_effect=[{}, notify.NotifyError("unavailable", net=True)]) as send:
            for _ in range(3):
                self.assertTrue(service.tick(start))
            self.assertEqual([call.args[1] for call in send.call_args_list], ["100", "200"])

        self.store = Store(self.path)
        restarted = self.scheduler()
        late = start + 14 * 86400
        with patch.object(notify, "send") as send:
            for _ in range(4):
                self.assertTrue(restarted.tick(late))
            self.assertFalse(restarted.tick(late))
            self.assertEqual([call.args[1] for call in send.call_args_list], ["100", "200"])
        self.assertEqual(restarted.view(late)["campaigns"][0]["last"]["due"], late)

    def test_calendar_keeps_local_time_across_dst(self):
        try:
            zone = ZoneInfo("Europe/Berlin")
        except ZoneInfoNotFoundError:
            self.skipTest("IANA zone data is not installed")
        schedule = tgschedule._schedule("2026-03-23T10:00", "weekly", None, None)
        first = datetime(2026, 3, 23, 9, tzinfo=timezone.utc).timestamp()
        second = datetime(2026, 3, 30, 8, tzinfo=timezone.utc).timestamp()
        self.assertEqual(tgschedule.slots(schedule, zone, first, -1), ((0, first), second))

    def test_subday_intervals_keep_elapsed_spacing_at_both_dst_transitions(self):
        try:
            zone = ZoneInfo("Europe/Berlin")
        except ZoneInfoNotFoundError:
            self.skipTest("IANA zone data is not installed")
        for day in ("2026-03-29", "2026-10-25"):
            with self.subTest(day=day):
                anchor = day + "T01:45"
                first = datetime.fromisoformat(anchor).replace(tzinfo=zone).timestamp()
                schedule = tgschedule._schedule(anchor, "interval", 30, "minutes")
                self.assertEqual(tgschedule.slots(schedule, zone, first + 3600, 0),
                                 ((2, first + 3600), first + 5400))
                self.assertEqual(tgschedule.slots(schedule, zone, first + 5399, 2),
                                 (None, first + 5400))

    def test_selected_job_does_not_follow_a_recreated_group_and_run_does_not_follow_a_new_chat(self):
        self.link("alpha", "100")
        self.link("beta", "200")
        service = self.scheduler()
        start = datetime(2026, 1, 5, 10, tzinfo=timezone.utc).timestamp()
        service.create({"text": "Selected", "anchor": "2026-01-05T10:00", "mode": "once",
                        "accounts": ["alpha", "beta"]}, start - 60)
        self.store.mutate(lambda st: st["panel_accounts"]["alpha"].update(generation="new-alpha"))
        new_invite = tggroups.invite(self.store, "alpha", "new-alpha", "test_bot", "123")
        token = parse_qs(urlsplit(new_invite).query)["start"][0]
        self.assertTrue(tggroups.consume(self.store, token, "101", "123:token", "en"))
        service.tick(start)
        self.link("beta", "201")
        with patch.object(notify, "send") as send:
            self.assertTrue(service.tick(start))
            self.assertTrue(service.tick(start))
            send.assert_not_called()
        job = service.view(start)["campaigns"][0]
        self.assertEqual((job["status"], job["last"]["skipped"]), ("done", 1))

    def test_startup_run_skips_a_client_that_relinked_before_delivery(self):
        service = self.scheduler()
        service.boot(1000)
        service.cancel("startup", "admins")
        self.assertTrue(service.tick(1300))
        self.store.mutate(lambda st: st.update(client_binding="new-client"))
        with patch.object(notify, "send") as send:
            self.assertTrue(service.tick(1300))
            self.assertTrue(service.tick(1300))
            send.assert_not_called()
        self.assertEqual(service.view(1300)["startup"][1]["last"]["skipped"], 1)

    def test_campaign_respects_telegram_rate_limit_and_delivers_on_retry(self):
        self.link("alpha", "100")
        service = self.scheduler()
        start = datetime(2026, 1, 5, 10, tzinfo=timezone.utc).timestamp()
        service.create({"text": "Retry", "anchor": "2026-01-05T10:00", "mode": "once",
                        "accounts": ["alpha"]}, start - 60)
        limited = notify.NotifyError("Rate limit", net=True, code=429, retry_after=39)
        with patch.object(notify, "send", side_effect=[limited, {}]) as send:
            service.tick(start)
            service.tick(start)
            self.assertFalse(service.tick(start + 38))
            self.assertEqual(send.call_count, 1)
            self.assertTrue(service.tick(start + 39))
            self.assertTrue(service.tick(start + 39))
        last = service.view(start + 39)["campaigns"][0]["last"]
        self.assertEqual((last["sent"], last["failed"]), (1, 0))

    def test_invalid_campaigns_do_not_change_the_schedule(self):
        self.link("alpha", "100")
        service = self.scheduler()
        start = datetime(2026, 1, 5, 10, tzinfo=timezone.utc).timestamp()
        body = {"text": "OK", "anchor": "2026-01-05T10:00", "mode": "once", "accounts": ["alpha"]}
        invalid = (
            ({"text": " \n "}, "text"), ({"text": "🎉" * 2049}, "text"), ({"text": "\ud800"}, "text"),
            ({"accounts": []}, "accounts"), ({"accounts": ["beta"]}, "accounts"),
            ({"anchor": "2026-02-29T10:00"}, "anchor"), ({"anchor": "2026-01-05T10:00+03:00"}, "anchor"),
            ({"anchor": "2026-01-05T09:00"}, "anchor"),
            ({"mode": "interval", "every": True, "unit": "hours"}, "every"),
            ({"mode": "interval", "every": 1201, "unit": "days"}, "every"),
            ({"mode": "interval", "every": 1, "unit": "years"}, "every"),
        )
        for changes, field in invalid:
            with self.subTest(field=field, changes=repr(changes)[:160]), self.assertRaises(HTTPError) as error:
                service.create(body | changes, start)
            self.assertEqual(error.exception.field, field)
        for zone in ("", "Europe/DoesNotExist", "../UTC"):
            with self.subTest(zone=zone), self.assertRaises(HTTPError) as error:
                service.timezone(zone)
            self.assertEqual(error.exception.field, "timezone")
        self.assertEqual(service.view(start)["zone"], "UTC")
        self.assertEqual(service.view(start)["campaigns"], [])
        service.create(body | {"text": "🎉" * 2048}, start)
        self.assertEqual(len(service.view(start)["campaigns"]), 1)

    def test_selected_campaign_waits_for_pool_path_then_resumes(self):
        self.link("alpha", "100")
        self.link("beta", "200")
        self.store.mutate(lambda st: st["settings"]["telegram"].update(via="auto"))
        start = datetime(2026, 1, 5, 10, tzinfo=timezone.utc).timestamp()
        scheduler = self.scheduler()
        scheduler.create({"text": "Selected only", "anchor": "2026-01-05T10:00", "mode": "once",
                          "accounts": ["beta"]}, start - 60)
        routes = []
        with (patch.object(notify, "pool_routes", lambda: routes), patch.object(notify, "paths", notify.Paths()),
              patch.object(notify, "_post_once", return_value={}) as post):
            scheduler.tick(start)
            scheduler.tick(start)
            post.assert_not_called()
            self.assertTrue(scheduler.view(start)["campaigns"][0]["sending"])
            routes.append("up:pool")
            self.assertFalse(scheduler.tick(start + 14))
            scheduler.tick(start + 15)
            scheduler.tick(start + 15)
            post.assert_called_once()
            self.assertIn(b'"chat_id": "200"', post.call_args.args[2])
            self.assertEqual(post.call_args.args[-1], "auto:pool")
            self.assertEqual(scheduler.view(start + 15)["campaigns"][0]["status"], "done")


class AutoTelegramTest(unittest.TestCase):
    def test_auto_tries_pool_only_and_remembers_working_exit(self):
        routes = ["up:first", "up:second"]
        with (patch.object(notify, "pool_routes", lambda: routes),
              patch.object(notify, "paths", notify.Paths()),
              patch.object(notify, "_post_once", side_effect=[notify.NotifyError("network", net=True), {"ok": 1}, {}]) as post):
            notify._post("123:a", "getMe", b"", "application/json", 1, "auto")
            notify._post("123:a", "getMe", b"", "application/json", 1, "auto")
            self.assertEqual([call.args[-1] for call in post.call_args_list],
                             ["auto:first", "auto:second", "auto:second"])
            routes.clear()
            with self.assertRaises(notify.NotifyError):
                notify._post("123:a", "getMe", b"", "application/json", 1, "auto")
            self.assertEqual(post.call_count, 3)
            self.assertIsNone(notify.paths.view("auto"))

    def test_a_missing_tunnel_cannot_fall_back_to_direct(self):
        with patch.object(notify, "router", lambda _: None), patch.object(notify, "_post_direct") as direct:
            with self.assertRaises(notify.NotifyError):
                notify._post_once("123:a", "getMe", b"", "application/json", 1, "auto:stale")
            direct.assert_not_called()


if __name__ == "__main__":
    unittest.main()

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import notify, tgbot, tgcard, tgcontrol, tgquality
from app.api import telegram
from app.i18n import Msg
from tests.test_v124 import decode, row_box


class TelegramQualityTest(unittest.TestCase):
    def setUp(self):
        self.ups = [{"name": f"Test {n}", "id": str(n), "num": n} for n in range(1, 8)]
        self.st = {"upstreams": self.ups, "routing": {"default": "direct", "balance": {"on": True}}}
        self.health = {u["id"]: {"healthy": True, "group_quality": "stable", "group_latency_ms": 52}
                       for u in self.ups}
        self.ops = SimpleNamespace(health=self.health.get, over_quota=lambda u: False, snapshot=lambda: self.st,
                                   panel=lambda: {"host": "example.org"}, version="2.4.0", status=dict,
                                   clients=lambda: [{"enabled": True}] * 27)
        self.bot = tgbot.Bot.__new__(tgbot.Bot)
        self.bot.ops = self.ops
        self.group = tgcontrol.GroupMenu("test", self.ops)

    def test_summary_separates_route_availability_from_color(self):
        for uid, value in zip("1234", ("loaded", "node_loaded", "udp_unknown", "checking")):
            self.health[uid]["condition"] = value
        self.health["5"]["group_quality"] = "slow"
        self.health["6"]["group_quality"] = "lossy"
        self.health["7"]["group_quality"] = "unreachable"
        info = self.bot._menu_info()
        self.assertEqual((info["clients"], info["exits"]), (27, (6, 7)))
        with patch.object(self.bot, "_card") as card, patch.object(self.bot, "_show_picture") as picture:
            self.bot.show_exits({"lang": "ru"}, None)
        self.assertEqual(card.call_args.args[2], {"up": 6, "total": 7, "disabled": 0, "pending": 0})
        buttons = picture.call_args.args[4]["inline_keyboard"]
        for u, button, icon, text in zip(self.ups, buttons[1:], "🔵🔵🟡⚪🟡🟡🔴",
                                         ("Под нагрузкой", "Узел под нагрузкой", "UDP не подтверждён", "Проверяется",
                                          "Высокая задержка", "Частичная доступность", "Недоступен")):
            row = dict(u, **self.bot._system_exit(u), own=True, primary=False, enabled=True)
            self.assertEqual(button[0]["text"], self.group._exit_button("ru", row))
            self.assertTrue(button[0]["text"].startswith(icon))
            self.assertIn(text, button[0]["text"])
            self.assertIn(text, self.bot._exit_header("ru", row)[1])
            self.assertIn(text, self.group._exit_header("ru", row)[1])

    def test_pending_disabled_and_transport_failure_override_old_readings(self):
        u = self.ups[0]
        for health, expected in (({}, "checking"), ({"state": "connecting"}, "checking"),
                                 ({"state": "monitor_unavailable"}, "monitor_unavailable"),
                                 ({"healthy": True, "group_probe_stale": True, "group_quality": "lossy"}, "checking"),
                                 ({"healthy": False, "condition": "loaded"}, "unavailable")):
            self.health["1"] = health
            row = self.bot._system_exit(u)
            self.assertEqual(tgquality.display(row["status"], row["condition"]), expected)
            self.assertEqual(self.bot._system_exit(dict(u, enabled=False))["status"], "disabled")

    def test_all_waiting_is_neutral_in_menu_and_exit_list(self):
        for h in self.health.values():
            h.clear()
        info = self.bot._menu_info()
        self.assertEqual(info["exits"], (0, 7))
        self.assertEqual(info["pending"], 7)
        self.assertEqual(tgcard._exit_color(*info["exits"], info["pending"]), tgcard.GRAY)
        self.ups[0]["enabled"] = False
        with patch.object(self.bot, "_card") as card, patch.object(self.bot, "_show_picture"):
            self.bot.show_exits({"lang": "ru"}, None)
        self.assertEqual(card.call_args.args[2], {"up": 0, "total": 7, "disabled": 1, "pending": 6})

    def test_png_and_caption_match_fallback_in_every_language(self):
        data = {"name": "<Test>", "status": "stable", "condition": "udp_unknown", "enabled": True,
                "own": False, "primary": False, "latency": 63, "udp_enabled": True, "issues": [],
                "icmp_probe": {"endpoint": [0, 4]},
                "probe": {"at": 970, "tls": [2, 2], "udp": [[0, 3], [0, 3]], "latency_ms": 63},
                "load": {"cpu": 98, "softirq": 81, "steal": 1, "rx_mbps": 35, "tx_pps": 1500},
                "timeline": [{}, {"checks": [1, 0, 0]}, {"checks": [2, 1, 0]}, {"aggregated": [0, 0, 1]}]}
        self.ops.exit_quality = lambda uid: data
        self.enterContext(patch.object(tgbot.time, "time", return_value=1000))
        for lang in tgcard.LANGS:
            for bot in (self.bot, self.group):
                with self.subTest(lang=lang, menu=type(bot).__name__), patch.object(bot, "_show_card") as photo:
                    bot.show_quality({"lang": lang}, "1", None)
                    png, caption = photo.call_args.args[2:4]
                    self.assertIn("🟡 <b>&lt;Test&gt;</b>", caption)
                    self.assertIn(tgquality.label(lang, "pool.udp_unknown"), caption)
                    self.assertIn("🟨 " + tgquality.label(lang, "quality.timeline_warning"), caption)
                    self.assertIn(tgbot.tr(lang, "ago_s", n=30), caption)
                    self.assertNotRegex(caption, r"CPU|softirq|steal|RX|TX|quality\.|pool\.")
                    self.assertTrue(tgbot.caption_fits(caption))
                    with patch.object(bot, "_card", return_value=None), patch.object(bot, "_show") as fallback:
                        bot.show_quality({"lang": lang}, "1", None)
                    text = fallback.call_args.args[1]
                    for line in ("🟡 ICMP · 0/4", "🟢 TLS · 2/2 · 63", "🟡 UDP · 0/6", caption.splitlines()[-1]):
                        self.assertIn(line, caption)
                        self.assertIn(line, text)
                    self.assertIn("⬜ 🟩 🟨 🟥", text)
                    _, _, rows = decode(png)
                    for i, color in enumerate((tgcard.ORANGE, tgcard.GREEN_TEXT, tgcard.ORANGE)):
                        _, y0, _, y1 = row_box(i, top=tgcard.PAD_Y + tgcard.HEAD)
                        self.assertTrue(any(bytes(color) * 3 in line for line in rows[y0:y1]))
                        self.assertFalse(any(bytes(tgcard.RED) * 3 in line for line in rows[y0:y1]))

    def test_protocol_warnings_and_missing_data(self):
        for tls, udp, issues, expected in (
            ([2, 2], [[2, 3], None], ["latency"], ("warn", "warn")),
            ([0, 2], [[0, 3]], [], ("bad", "bad")),
            ([1, 2], [[3, 3]], [], ("warn", "ok")),
            (None, None, [], ("idle", "idle")),
        ):
            data = dict(status="stable", timeline=[], udp_enabled=True, issues=issues, probe=dict(tls=tls, udp=udp))
            card = tgquality.readings(data)
            self.assertEqual(tuple(tgquality.probe_tone(card, p) for p in ("TLS", "UDP")), expected)
            off = tgquality.readings(dict(data, udp_enabled=False))
            self.assertEqual(list(tgquality.probe_lines("ru", off, None))[-1], "⚪ UDP отключён")
            for status in ("disabled", "monitor_unavailable"):
                self.assertFalse(tgquality.readings(dict(data, status=status))["probes"])

    def test_manual_check_never_attributes_a_fallback_reply_to_the_selected_exit(self):
        self.ops.probe = telegram.bot_ops.probe
        with patch.object(telegram.engine, "probe", return_value={"ok": True, "udp": False}) as probe:
            for bot in (self.bot, self.group):
                text = bot.do_probe({"lang": "ru"}, "1")
                self.assertIn("нет ответа UDP", text)
                probe.assert_called_with("up:1", exact=True)
            probe.return_value = {"ok": False, "error": Msg("quality.transport_down")}
            text = self.bot.do_probe({"lang": "ru"}, "1")
            self.assertIn("Проверка недоступна", text)
            self.assertNotIn("не отвечает", text)
            probe.return_value = {"ok": True}
            self.assertNotIn("UDP", self.bot.do_probe({"lang": "ru"}, "direct"))
            probe.assert_called_with("direct", exact=False)
        self.assertNotIn("резерв", notify.render("ru", "exit_down", name="test"))

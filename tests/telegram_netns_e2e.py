"""Telegram Auto and startup broadcasts over marked DNS/HTTPS in an isolated Linux netns."""
import base64
import http.server
import json
import os
from pathlib import Path
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from email import policy
from email.parser import BytesParser
from unittest.mock import patch

from e2e_servers import dns_answer


HOST = "bot-api.example.test"
SERVER_IP = "192.0.2.10"
TOKEN = "12345:test"


class DNS(socketserver.BaseRequestHandler):
    def handle(self):
        query, sock = self.request
        sock.sendto(dns_answer(query, {HOST: SERVER_IP}), self.client_address)


class BotAPI(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        ctype = self.headers["Content-Type"]
        if ctype.startswith("multipart/"):
            message = BytesParser(policy=policy.default).parsebytes(f"Content-Type: {ctype}\r\n\r\n".encode() + raw)
            body = {part.get_param("name", header="content-disposition"):
                    part.get_payload(decode=True) if part.get_filename() else part.get_payload(decode=True).decode()
                    for part in message.iter_parts()}
        else:
            body = json.loads(raw)
        self.server.requests.append((self.path, body))
        data = b'{"ok":true,"result":{"message_id":1}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def ip(*args):
    subprocess.run(["ip", *args], check=True)


def serve(test, server):
    test.addCleanup(server.server_close)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    test.addCleanup(thread.join)
    test.addCleanup(server.shutdown)


class TelegramNetnsTest(unittest.TestCase):
    def test_two_startup_broadcasts_wait_and_use_a_working_pool_exit(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"DRY_RUN": "1", "DATA_DIR": str(directory),
                                                 "PANEL_PASSWORD": "test-password"}))
        from app import config, nftgen, notify, panel, tggroups
        from app.api import telegram
        from app.i18n import Msg

        engine, store, scheduler = panel.engine, panel.store, telegram.scheduler
        engine.target = SimpleNamespace(pid=os.getpid())
        engine.rt = {name: SimpleNamespace(num=num) for num, name in enumerate(("private", "first", "second"), 1)}
        engine.health = {name: {"healthy": True} for name in engine.rt}
        engine.clients = [{"public_key": "client", "enabled": True}, {"public_key": "disabled", "enabled": False}]

        def seed(st):
            st["settings"]["telegram"] = notify.defaults() | {"enabled": True, "clients": True,
                                                               "token": TOKEN, "via": "auto"}
            st["upstreams"] = [{"id": name, "num": route.num, "name": name} for name, route in engine.rt.items()]
            st["upstreams"][0]["pool_access"] = {"scope": "closed", "clients": []}
            st["panel_accounts"] = {"team": {"enabled": True, "generation": "one"}}
            st["telegram_groups"] = {"team": {"link": {"chat": "100", "bot": "12345", "generation": "one",
                                                       "id": "admin-link", "lang": "en"}}}
            st["client_owners"] = {"client": "team"}
            for chat, pk, token in (("200", "client", "a" * 24), ("300", "disabled", "b" * 24)):
                st["shares"][token] = {"pk": pk}
                st.setdefault("telegram_client_links", {})[chat] = {
                    "pk": pk, "tok": token, "bot": "12345", "lang": "en",
                }
        store.mutate(seed)
        self.assertEqual(engine.telegram_pool_routes(), ["up:first", "up:second"])

        ip("link", "set", "lo", "up")
        ip("addr", "add", "1.1.1.1/32", "dev", "lo")
        ip("addr", "add", SERVER_IP + "/32", "dev", "lo")
        # Evaluate policy rules before local delivery, including for the test DNS server.
        ip("rule", "add", "priority", "100", "lookup", "local")
        ip("rule", "del", "priority", "0", "lookup", "local")
        for num in (2, 3):
            ip("rule", "add", "priority", str(num + 10), "fwmark", str(nftgen.mark_for(num)), "prohibit")

        cert, key = directory / "cert.pem", directory / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", f"/CN={HOST}", "-addext", f"subjectAltName=DNS:{HOST}",
                        "-out", cert, "-keyout", key], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
        dns = socketserver.UDPServer(("1.1.1.1", 53), DNS)
        serve(self, dns)
        api = http.server.ThreadingHTTPServer((SERVER_IP, 443), BotAPI)
        api.requests = []
        api.socket = context.wrap_socket(api.socket, server_side=True)
        serve(self, api)

        self.enterContext(patch.dict(os.environ, {"SSL_CERT_FILE": str(cert)}))
        self.enterContext(patch.object(config, "DRY_RUN", False))
        self.enterContext(patch.object(notify, "API", f"https://{HOST}"))
        self.enterContext(patch.object(notify, "paths", notify.Paths()))
        self.enterContext(patch.object(notify, "_post_direct", side_effect=AssertionError("direct route used")))

        scheduler.boot(1000)
        scheduler.boot(1020)
        self.assertFalse(scheduler.tick(1319))
        self.assertFalse(scheduler.tick(1320))
        engine.telegram_vpn_ready = True
        self.assertTrue(scheduler.tick(1320))
        self.assertTrue(scheduler.tick(1320))
        self.assertTrue(scheduler.tick(1320))
        self.assertTrue(scheduler.tick(1320))
        self.assertEqual(api.requests, [])
        self.assertFalse(scheduler.tick(1334))

        ip("rule", "del", "priority", "13")
        for _ in range(4):
            self.assertTrue(scheduler.tick(1335))
        self.assertFalse(scheduler.tick(1335))
        self.assertEqual([body["chat_id"] for _, body in api.requests], ["100", "200"])
        self.assertEqual([body["text"] for _, body in api.requests],
                         [notify.group_text("en", key) for key in ("ready_admins", "ready_clients")])
        self.assertTrue(all(path == f"/bot{TOKEN}/sendMessage" for path, _ in api.requests))
        self.assertEqual(notify.paths.view("auto")["via"], "up:second")
        self.assertEqual([job["status"] for job in scheduler.view(1335)["startup"]], ["done", "done"])

        bot, groups = telegram.bot, telegram.group_notifications
        event = Msg("ev.client_first", name="First client", pk="client")
        engine.event("info", event)
        self.assertTrue(bot._remind_q.empty())
        self.assertTrue(groups.events.empty())
        tggroups.set_preferences(store, "team", "one", {"client_first": True})
        engine.event("info", event)
        groups.deliver(groups.events.get_nowait())
        bot._reminders.append([*bot._remind_q.get_nowait(), set()])
        self.assertTrue(bot.remind_flush(now=time.time()))
        self.assertEqual([body["chat_id"] for _, body in api.requests[2:]], ["100", "200"])

        store.mutate(lambda st: st["limits"].update(client={"expires": time.time() + 3600}))
        engine.event("info", Msg("ev.client_expiring", name="First client", pk="client", date="2026-12-12", days=1))
        reminder = bot._remind_q.get_nowait()
        group_notice = groups.events.get_nowait()
        store.mutate(lambda st: st["settings"]["telegram"].update(clients=False))
        groups.deliver(group_notice)
        bot._reminders.append([*reminder, set()])
        self.assertTrue(bot.remind_flush(now=time.time()))
        self.assertEqual(len(api.requests), 4)

        encoded = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aKioAAAAASUVORK5CYII="
        scheduler.create({"mode": "now", "text": "Photo", "photo": encoded, "accounts": ["team"]}, now=1400)
        for _ in range(3):
            self.assertTrue(scheduler.tick(1400))
        self.assertFalse(scheduler.tick(1400))
        self.assertEqual(api.requests[4:], [(f"/bot{TOKEN}/sendPhoto", {
            "chat_id": "100", "caption": "Photo", "photo": base64.b64decode(encoded),
        })])


if __name__ == "__main__":
    namespace = os.stat("/proc/self/ns/net").st_ino
    if len(sys.argv) == 1:
        sys.exit(subprocess.run(["unshare", "--net", "--", sys.executable, "-B", __file__, str(namespace)]).returncode)
    if namespace == int(sys.argv.pop()):
        raise SystemExit("Telegram network tests require an isolated network namespace")
    unittest.main()

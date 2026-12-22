"""Сессии администраторов и изоляция групп."""
import copy
import json
import os
import random
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("DRY_RUN", "1")
os.environ.setdefault("PANEL_PASSWORD", "test-password")

from app import balance, checks, nftgen, notify, tgbot, tggroups, totp, updates  # noqa: E402
from app.api import auth, backup, clients, exits, routing, state, telegram  # noqa: E402
from app.engine import Engine, sni  # noqa: E402
from app.engine.common import HelperRT, UpRT  # noqa: E402
from app.engine.routes import RoutesMixin  # noqa: E402
from app.engine.speed import SpeedMixin  # noqa: E402
from app.engine.tunnels import GROUP_ICMP_MAX_INTERVAL, GROUP_ICMP_MIN_INTERVAL, TunnelsMixin  # noqa: E402
from app.store import Store  # noqa: E402
from app.web import HTTPError  # noqa: E402


class GroupAccountTest(unittest.TestCase):
    def setUp(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(os.path.join(data, "state.json"))
        self.enterContext(mock.patch.object(auth, "store", self.store))
        auth.create_account("anna", "anna-test-password")
        self.cookie = self.store.peek(lambda st: auth.account_session("anna", st["panel_accounts"]["anna"]["generation"]))

    def request(self, scope, **params):
        return SimpleNamespace(method="GET", headers={}, path="/api/state", cookies={auth.COOKIE: self.cookie},
                               params=params, scope=scope, account=None, authed=False)

    def test_only_registered_scopes_and_owned_objects_are_accessible(self):
        def seed(st):
            st["client_owners"] = {"own": "anna", "other": "boris"}
            st["upstreams"] = [{"id": "u1", "owner": "anna", "verified": True},
                               {"id": "u2", "owner": "boris", "verified": True}]
        self.store.mutate(seed)
        for fn, scope in ((clients.user_config, "client"), (clients.put_client_dns, "client"),
                          (clients.client_speed_history, "client"), (state.put_settings, None),
                          (exits.edit_upstream, "manage-exit"), (state.get_state, "session"),
                          (exits.probe, None), (backup.get_backup, None)):
            self.assertEqual(auth.app.scopes.get(fn), scope)
        for scope, params in (("client", {"pk": "own"}), ("exit", {"uid": "u1"}), ("create-client", {})):
            req = self.request(scope, **params)
            with mock.patch.object(auth.engine, "_group_exit_available", return_value=True):
                auth.auth_mw(req)
            self.assertTrue(req.authed)
            self.assertEqual(req.account, "anna")
        for scope, params in ((None, {}), ("client", {"pk": "other"}), ("exit", {"uid": "u2"})):
            with self.subTest(scope=scope), self.assertRaises(HTTPError) as err:
                auth.auth_mw(self.request(scope, **params))
            self.assertEqual(err.exception.code, 403)

    def test_password_reset_and_disable_revoke_existing_sessions(self):
        self.assertEqual(auth.session_account(self.cookie), "anna")
        auth.edit_account(SimpleNamespace(json=lambda: {"password": "another-test-password"}), "anna")
        self.assertIsNone(auth.session_account(self.cookie))
        updated = self.store.peek(lambda st: auth.account_session("anna", st["panel_accounts"]["anna"]["generation"]))
        for enabled in (False, True):
            auth.edit_account(SimpleNamespace(json=lambda: {"enabled": enabled}), "anna")
            self.assertIsNone(auth.session_account(updated))

    def test_group_admin_cannot_manually_move_even_own_client(self):
        self.store.mutate(lambda st: st.update(client_owners={"own": "anna"}))
        for verb, handler in (("GET", routing.client_exit_move_options), ("POST", routing.move_client_exit)):
            req = self.request(auth.app.scopes.get(handler), pk="own")
            req.method, req.path = verb, "/api/client-exit-move/own"
            with self.assertRaises(HTTPError) as err:
                auth.auth_mw(req)
            self.assertEqual(err.exception.code, 403)

    def test_create_client_requires_live_exit_or_system_exception(self):
        self.store.mutate(lambda st: st.update(
            upstreams=[{"id": "u1", "owner": "anna", "verified": True}],
            group_exit_outages={"anna": {"warn_at": 1, "reason": "unavailable"}},
        ))
        with mock.patch.object(auth.engine, "_group_exit_available", return_value=False):
            with self.assertRaises(HTTPError) as err:
                auth.auth_mw(self.request("create-client"))
            self.assertEqual(err.exception.detail.key, "err.own_exit_required")
            auth.edit_account(SimpleNamespace(json=lambda: {"allow_no_exit": True}), "anna")
            auth.auth_mw(self.request("create-client"))
            self.assertFalse(self.store.snapshot().get("group_exit_outages"))
            auth.edit_account(SimpleNamespace(json=lambda: {"allow_no_exit": False}), "anna")
            with self.assertRaises(HTTPError):
                auth.auth_mw(self.request("create-client"))
        with mock.patch.object(auth.engine, "_group_exit_available", return_value=True):
            auth.auth_mw(self.request("create-client"))

    def test_account_directory_is_only_in_system_state(self):
        expected = [{"username": "anna", "enabled": True, "totp": False}]
        self.assertEqual(auth.accounts(None)["accounts"], expected)
        with mock.patch.object(state, "store", self.store):
            self.assertEqual(state.get_state(None)["accounts"], expected)
            req = self.request("session")
            auth.auth_mw(req)
            self.assertNotIn("accounts", state.get_state(req))

    def test_group_telegram_link_and_settings_via_scoped_handlers(self):
        self.store.mutate(lambda st: st["settings"].update(
            telegram=notify.defaults() | {"enabled": True, "token": "123:fake"}))
        req = self.request(auth.app.scopes[telegram.group_telegram_link])
        auth.auth_mw(req)
        with (mock.patch.object(telegram, "store", self.store),
              mock.patch.object(telegram.bot, "link_username", return_value="example_bot")):
            url = telegram.group_telegram_link(req)["url"]
            token = url.rsplit("=", 1)[-1]
            self.assertTrue(tggroups.consume(self.store, token, "100", "123:fake", "en"))
            req.json = lambda: {"balance": True}
            telegram.group_telegram_events(req)
            self.assertTrue(self.store.peek(lambda st: st["telegram_groups"]["anna"]["events"]["balance"]))
            telegram.group_telegram_unlink(req)
            self.assertIsNone(self.store.peek(lambda st: tggroups.binding(st, "anna", notify.cfg_of(st))))
        for verb, handler in (("GET", telegram.telegram_campaign_draft), ("PUT", telegram.telegram_edit_campaign),
                              ("DELETE", telegram.telegram_cancel_campaign), ("POST", telegram.telegram_create_campaign)):
            req = self.request(auth.app.scopes.get(handler), cid="abc")
            req.method, req.path = verb, "/api/telegram/campaigns" + ("" if verb == "POST" else "/abc")
            with self.subTest(verb=verb), self.assertRaises(HTTPError) as err:
                auth.auth_mw(req)
            self.assertEqual(err.exception.code, 403)

    def test_outage_and_balance_notifications_use_group_visibility(self):
        auth.create_account("boris", "boris-test-password")
        self.store.mutate(lambda st: st.update(upstreams=[
            {"id": "exit", "owner": "anna", "name": "Anna exit", "shared_groups": ["boris"], "verified": True},
            {"id": "hidden", "owner": "boris", "name": "Hidden route",
             "pool_access": {"scope": "owner", "clients": []}, "verified": True},
        ], client_owners={"own": "anna", "guest": "boris"}))
        self.store.mutate(lambda st: st["settings"].update(
            telegram=notify.defaults() | {"enabled": True, "token": "123:fake"}))
        for account, chat in (("anna", "100"), ("boris", "200")):
            generation = self.store.peek(lambda st: st["panel_accounts"][account]["generation"])
            token = tggroups.invite(self.store, account, generation, "bot", "123").rsplit("=", 1)[-1]
            self.assertTrue(tggroups.consume(self.store, token, chat, "123:fake", "en"))
            tggroups.set_preferences(self.store, account, generation, {"balance": True})

        engine = Engine(self.store)
        ready = {"exit"}
        engine.health = {"exit": {"healthy": True}, "hidden": {"healthy": False}}
        worker = tggroups.GroupNotifications(self.store, engine, SimpleNamespace(host_fn=lambda _: "test"))
        with (mock.patch.object(state, "engine", engine),
              mock.patch.object(engine, "_group_exit_available", side_effect=lambda st, u, skip: u["id"] in ready),
              mock.patch.object(notify, "send") as send):
            worker.exit_status(self.store.snapshot())
            # Сначала известна недоступность частного выхода Бориса.
            self.assertEqual(worker.events.get_nowait()[3], "boris")
            ready.clear()
            worker.exit_status(self.store.snapshot())
            worker.deliver(worker.events.get_nowait())
            worker.deliver(worker.events.get_nowait())
            self.assertEqual({call.args[1] for call in send.call_args_list}, {"100", "200"})
            self.assertTrue(all("Available exits you manage: 0" in call.args[2] for call in send.call_args_list))

            worker.balance([{"group": "boris", "client": "guest", "client_name": "Guest name",
                             "from": "exit", "from_owner": "anna", "to": "hidden", "to_owner": "boris",
                             "status": "applied", "reason": "route_changed"}])
            worker.deliver(worker.events.get_nowait())
            self.assertEqual(send.call_args.args[1], "100")
            self.assertIn("outside your group: 1", send.call_args.args[2])
            self.assertNotIn("Guest name", send.call_args.args[2])
            self.assertNotIn("Hidden route", send.call_args.args[2])

    def test_owner_can_grant_exit_management_with_revision(self):
        auth.create_account("boris", "boris-test-password")
        auth.create_account("vera", "vera-test-password")
        self.store.mutate(lambda st: st.update(upstreams=[{"id": "u1", "owner": "anna", "name": "Exit",
                                                          "verified": True}]))
        eng = Engine(self.store)
        outgoing = self.request("exit", uid="u1")
        auth.auth_mw(outgoing)

        def change(group, enabled, revision, request=outgoing):
            request.json = lambda: {"group": group, "enabled": enabled, "expected_revision": revision}
            return exits.edit_exit_sharing(request, "u1")

        with (mock.patch.object(exits, "engine", eng), mock.patch.object(exits, "store", self.store)):
            change("boris", True, None)
            first = self.store.snapshot()["upstreams"][0]
            self.assertTrue(Store.can_add_client(self.store.snapshot(), "boris"))
            self.assertFalse(Store.can_add_client(self.store.snapshot(), "vera"))
            self.assertTrue(Store.pool_allows(first, "vera-peer", "vera"))
            self.assertNotIn("pool_access", first)
            auth._account_permission(self.store.snapshot(), "boris", "manage-exit", {"uid": "u1"})
            with self.assertRaises(HTTPError) as err:
                change("vera", True, None)
            self.assertEqual(err.exception.code, 409)
            with self.assertRaises(HTTPError) as err:
                auth._account_permission(self.store.snapshot(), "boris", "exit", {"uid": "u1"})
            self.assertEqual(err.exception.code, 403)
            change("boris", False, first["share_revision"], SimpleNamespace(account=None))
            with self.assertRaises(HTTPError) as err:
                change("boris", True, first["share_revision"])
            self.assertEqual(err.exception.code, 409)
        self.assertFalse(Store.can_add_client(self.store.snapshot(), "boris"))

    def test_closed_shared_exit_keeps_pool_and_individual_key_access_separate(self):
        auth.create_account("boris", "boris-test-password")
        auth.create_account("vera", "vera-test-password")
        self.store.mutate(lambda st: st.update(
            upstreams=[{"id": "u1", "num": 1, "owner": "anna", "name": "Private", "verified": True,
                        "config": "socks5://192.0.2.2:1080",
                        "pool_access": {"scope": "owner", "clients": ["vera-key"]}}],
            client_owners={"vera-key": "vera", "boris-key": "boris"},
        ))
        eng = Engine(self.store)
        owner = self.request("exit", uid="u1")
        auth.auth_mw(owner)
        owner.json = lambda: {"group": "boris", "enabled": True, "expected_revision": None}
        with (mock.patch.object(exits, "engine", eng), mock.patch.object(exits, "store", self.store),
              mock.patch.object(state, "engine", eng), mock.patch.object(state, "store", self.store)):
            sharing = exits.edit_exit_sharing(owner, "u1")["sharing"]
            self.assertNotIn("mode", sharing)
            self.assertTrue(sharing["can_grant"])
            self.assertNotIn("mode", exits.get_exit_sharing(owner, "u1"))
            self.assertEqual(exits.get_exit_sharing(None, "u1")["mode"], "owner")
            self.assertEqual(sharing["impacts"]["boris"], {"auto": 0, "block": 0, "last": True})
            st = self.store.snapshot()
            u, = st["upstreams"]
            self.assertTrue(Store.can_add_client(st, "boris"))
            self.assertFalse(Store.can_add_client(st, "vera"))
            self.assertTrue(Store.pool_allows(u, "vera-key", "vera"))
            self.assertFalse(Store.pool_allows(u, "another-vera-key", "vera"))
            self.assertEqual(state._visible_group_exits(st, "vera")[0][0]["scope"], "key")
            self.assertEqual(state._visible_group_exits(st, "boris")[0][0]["scope"], "shared")
            owned, = state._state_view("anna")["upstreams"]
            self.assertNotIn("pool_access", owned)
            self.assertNotIn("mode", owned["sharing"])
            recipient = state._state_view("boris")
            delegated, = recipient["upstreams"]
            self.assertEqual(delegated["id"], "u1")
            self.assertEqual(delegated["scope"], "shared")
            self.assertEqual(delegated["kind"], "socks5")
            self.assertIsNone(delegated["sharing"])
            self.assertFalse(delegated["primary"])
            self.assertNotIn("pool_access", delegated)
            self.assertNotIn("config", delegated)
            self.assertEqual(recipient["pool"], [])
            self.assertEqual(recipient["exit_quality"][0]["scope"], "shared")
            self.assertEqual(state._state_view("vera")["upstreams"], [])
            system, = state._state_view()["upstreams"]
            self.assertEqual(system["pool_access"]["scope"], "owner")
            self.assertEqual(system["sharing"]["mode"], "owner")
            with self.assertRaises(HTTPError) as err:
                exits.get_exit_sharing(SimpleNamespace(account="boris"), "u1")
            self.assertEqual(err.exception.code, 403)

            self.store.mutate(lambda s: s["clients"].update({"boris-key": {
                **Store.pin_fields("u1", shared=True), "fixed_fallback": "block"}}))
            revoke = {"group": "boris", "enabled": False, "expected_revision": sharing["revision"],
                      "expected_impact": sharing["impacts"]["boris"]}
            owner.json = lambda: revoke
            with self.assertRaises(HTTPError) as err:
                exits.edit_exit_sharing(owner, "u1")
            self.assertEqual(err.exception.detail.key, "err.exit_share_impact_changed")
            revoke["expected_impact"] = exits.get_exit_sharing(owner, "u1")["impacts"]["boris"]
            self.assertEqual(revoke["expected_impact"]["block"], 1)
            exits.edit_exit_sharing(owner, "u1")
            st = self.store.snapshot()
            self.assertFalse(Store.pool_allows(st["upstreams"][0], "boris-key", "boris"))
            self.assertTrue(Store.pool_allows(st["upstreams"][0], "vera-key", "vera"))
            self.assertEqual(state._state_view("boris")["upstreams"], [])

    def test_delegated_admin_can_edit_and_toggle_but_cannot_manage_access_or_delete(self):
        auth.create_account("boris", "boris-test-password")
        config = "socks5://192.0.2.2:1080"
        self.store.mutate(lambda st: st.update(upstreams=[
            {"id": "u1", "num": 1, "name": "Private", "owner": "boris", "shared_groups": ["anna"],
             "config": config, "verified": True, "rate_down": 100, "rate_up": 50},
            {"id": "u2", "owner": "boris"},
        ]))
        req = self.request(auth.app.scopes[exits.edit_upstream], uid="u1")
        auth.auth_mw(req)
        eng = Engine(self.store)
        with mock.patch.multiple(exits, engine=eng, store=self.store):
            config_req = self.request(auth.app.scopes[exits.get_upstream_config], uid="u1")
            auth.auth_mw(config_req)
            self.assertEqual(exits.get_upstream_config(config_req, "u1"), {"config": config})
            personal_or_system_fields = ({"primary": True}, {"shared_groups": []}, {"pool_access": None})
            for body in personal_or_system_fields:
                req.json = lambda: body
                with self.subTest(body=body), self.assertRaises(HTTPError) as err:
                    exits.edit_upstream(req, "u1")
                self.assertEqual(err.exception.code, 403)
            edited = {"name": "Updated", "config": "socks5://192.0.2.3:1080",
                      "rate_down": 80, "quota_gb": 3, "group_preference": "preferred"}
            req.json = lambda: edited
            exits.edit_upstream(req, "u1")
            req.json = lambda: {"enabled": False}
            exits.edit_upstream(req, "u1")
            saved = Store.upstream(self.store.snapshot(), "u1")
            self.assertEqual((saved["name"], saved["config"], saved["rate_down"], saved["quota"],
                              saved["group_preference"], saved["enabled"], saved["owner"], saved["shared_groups"]),
                             ("Updated", edited["config"], 80, 3 * 1024 ** 3, "preferred", False, "boris", ["anna"]))
            for handler in (exits.get_exit_delete_info, exits.del_upstream,
                            exits.get_exit_sharing, exits.edit_exit_sharing):
                with self.subTest(handler=handler.__name__), self.assertRaises(HTTPError) as err:
                    auth.auth_mw(self.request(auth.app.scopes[handler], uid="u1"))
                self.assertEqual(err.exception.code, 403)
            for handler in (exits.get_upstream_config, exits.edit_upstream):
                with self.assertRaises(HTTPError) as err:
                    auth.auth_mw(self.request(auth.app.scopes[handler], uid="u2"))
                self.assertEqual(err.exception.code, 403)

            self.store.mutate(lambda st: Store.upstream(st, "u1").update(shared_groups=[]))
            for handler, prepared_req in ((exits.get_upstream_config, config_req), (exits.edit_upstream, req)):
                with self.assertRaises(HTTPError) as err:
                    handler(prepared_req, "u1")
                self.assertEqual(err.exception.code, 403)

    def test_only_system_admin_can_read_or_change_a_non_delegable_exit_mode(self):
        auth.create_account("boris", "boris-test-password")
        self.store.mutate(lambda st: st.update(upstreams=[
            {"id": "u1", "num": 1, "owner": "anna", "name": "Private",
             "pool_access": {"scope": "selected", "clients": []}},
        ]))
        eng = Engine(self.store)
        owner = self.request("exit", uid="u1")
        auth.auth_mw(owner)
        body = {"group": "boris", "enabled": True, "expected_revision": None}
        owner.json = lambda: body
        system = SimpleNamespace(json=lambda: body)
        with mock.patch.multiple(exits, engine=eng, store=self.store):
            owner_sharing = exits.get_exit_sharing(owner, "u1")
            self.assertFalse(owner_sharing["can_grant"])
            self.assertNotIn("mode", owner_sharing)
            self.assertEqual(exits.get_exit_sharing(system, "u1")["mode"], "selected")
            for req, key in ((owner, "err.exit_share_unavailable"), (system, "err.exit_share_selected")):
                with self.assertRaises(HTTPError) as err:
                    exits.edit_exit_sharing(req, "u1")
                self.assertEqual(err.exception.detail.key, key)
            body = {"pool_access": None}
            with self.assertRaises(HTTPError) as err:
                exits.edit_upstream(owner, "u1")
            self.assertEqual(err.exception.code, 403)
            self.assertEqual(exits.get_exit_sharing(system, "u1")["mode"], "selected")
            exits.edit_upstream(system, "u1")
            self.assertEqual(exits.get_exit_sharing(system, "u1")["mode"], "shared")
            self.assertTrue(exits.get_exit_sharing(owner, "u1")["can_grant"])

    def test_backup_roundtrips_group_grants_and_protects_shared_pins_from_old_panels(self):
        auth.create_account("boris", "boris-test-password")
        peer = "A" * 43 + "="
        def seed(st):
            st["upstreams"] = [{"id": "u1", "num": 1, "name": "Exit", "owner": "anna", "verified": True,
                                "config": "socks5://192.0.2.2:1080", "shared_groups": ["boris"],
                                "pool_access": {"scope": "owner", "clients": []}}]
            st["client_owners"] = {peer: "boris"}
            st["clients"][peer] = {**Store.pin_fields("u1", shared=True), "fixed_fallback": "block"}
        self.store.mutate(seed)
        with mock.patch.object(backup, "store", self.store):
            saved = backup.make_backup()
        self.assertEqual(saved["format"], backup.SHARED_EXIT_BACKUP_FORMAT)
        old_pin = saved["state"]["clients"][peer]["fixed_exit"]
        self.assertFalse(checks.ID_RE.fullmatch(old_pin))
        restored = self.store.snapshot()
        backup.restore_state(restored, backup.clean_backup_state(saved["state"]))
        u, = restored["upstreams"]
        self.assertEqual(u["owner"], "anna")
        self.assertEqual(u["shared_groups"], ["boris"])
        self.assertTrue(Store.pool_allows(u, peer, "boris"))
        self.assertFalse(Store.pool_allows(u, "other", "vera"))
        self.assertEqual(Store.fixed_exit(restored["clients"][peer]), "u1")
        self.assertEqual(restored["clients"][peer]["fixed_fallback"], "block")
        body = {"backup": saved}
        eng = Engine(self.store)
        with (mock.patch.object(backup, "store", self.store), mock.patch.object(backup, "engine", eng),
              mock.patch.object(eng, "refresh_lists")):
            req = SimpleNamespace(json=lambda _: body)
            with self.assertRaises(HTTPError) as err:
                backup.restore_backup(req)
            self.assertEqual(err.exception.detail.key, "err.backup_sharing_groups_changed")
            body["confirmed_sharing_groups"] = ["anna", "boris"]
            self.assertTrue(backup.restore_backup(req)["ok"])

    def test_group_state_shares_installed_release_without_update_status(self):
        req = self.request("session")
        auth.auth_mw(req)
        with mock.patch.object(state, "store", self.store), mock.patch.object(updates, "REPO", "owner/extended"):
            group = state.get_state(req)["version"]
            system = state.get_state(None)["version"]
        self.assertEqual(group, {"current": updates.VERSION,
                                 "notes_url": f"https://github.com/owner/extended/releases/tag/v{updates.VERSION}"})
        self.assertEqual(group, {key: system[key] for key in group})
        self.assertIn("available", system)

    def test_owned_exit_counts_active_clients_even_when_excluded_from_the_pool(self):
        private, idle, public = (
            {"id": uid, "name": uid, "num": num, "config": "socks5://192.0.2.2:1080"}
            for num, uid in enumerate(("private", "idle", "public"), 1)
        )
        private.update(owner="anna", shared_groups=["boris"],
                       pool_access={"scope": "owner", "clients": ["individual"]})
        idle["owner"] = "anna"
        self.store.mutate(lambda st: st.update(
            upstreams=[private, idle, public],
            routing={**st["routing"], "balance": {"skip": ["private"]}},
        ))
        eng = Engine(self.store)
        eng.acct_state = "ok"
        eng.recent_client_exits = {
            "own": ["private", "private", "public"],
            "delegated": ["private"],
            "individual": ["private"],
        }
        with mock.patch.multiple(state, engine=eng, store=self.store):
            view = state._state_view("anna")
            self.assertEqual({u["id"]: u["active_clients"] for u in view["upstreams"]},
                             {"private": 3, "idle": 0})
            self.assertEqual(view["pool_active_clients"], 1)
            eng.acct_state = "off"
            view = state._state_view("anna")
            self.assertTrue(all(u["active_clients"] is None for u in view["upstreams"]))
            self.assertIsNone(view["pool_active_clients"])

    def test_group_header_traffic_sums_only_its_clients(self):
        self.store.mutate(lambda st: st.update(client_owners={"first": "anna", "second": "anna", "guest": "boris"}))
        engine = Engine(self.store)
        now = time.time()
        engine.clients = [
            {"ip": f"10.8.1.{i}", "public_key": key, "enabled": enabled, "live": {"handshake": now - age}}
            for i, (key, enabled, age) in enumerate(
                [("first", True, 20), ("second", False, 20), ("guest", True, 20), ("system", True, 200)], 2)
        ]
        engine.traffic.data = {key: {"total": totals}
                               for key, totals in zip(("first", "second", "guest", "system"),
                                                      ([500, 300], [100, 200], [4000, 1000], [3000, 7000]))}
        with (mock.patch.object(state, "engine", engine), mock.patch.object(state, "store", self.store)):
            group = state.get_state(SimpleNamespace(account="anna", headers={}))
            self.assertEqual(state._state_view("boris")["group_traffic"], {"total_rx": 4000, "total_tx": 1000})
            system = state.get_state(None)
        self.assertEqual(group["group_traffic"], {"total_rx": 600, "total_tx": 500})
        self.assertEqual((group["client_total"], group["client_online"]), (4, 2))
        self.assertEqual((system["client_total"], system["client_online"]), (4, 2))
        self.assertEqual(len(group["clients"]), 2)
        self.assertNotIn("server_traffic", group)

    def test_custom_system_login_and_installer_password(self):
        password = "custom system password"
        installed = auth._password_record(password)
        previous = auth.make_session()
        with (mock.patch.multiple(auth, SYSTEM_ACCOUNT="edge-owner", INSTALL_PASSWORD=installed, _fails={}),
              mock.patch.object(auth, "custom_password", return_value=None),
              mock.patch.object(auth.totp, "load", return_value=None),
              mock.patch.object(auth.notifier, "event")):
            def login(name):
                req = SimpleNamespace(json=lambda **_: {"username": name, "password": password},
                                      cookie=mock.Mock(), headers={})
                return auth._login(req, "192.0.2.103")

            for name in ("admin", ""):
                with self.subTest(username=name), self.assertRaises(HTTPError):
                    login(name)
            self.assertEqual(login("edge-owner"), {"ok": True})
            self.assertFalse(auth.check_session(previous))
            self.assertTrue(auth.check_session(auth.make_session()))
            with self.assertRaises(HTTPError):
                auth.create_account("edge-owner", "ordinary account password")
        changed = auth._password_record("new system password")
        with mock.patch.object(auth, "INSTALL_PASSWORD", installed), mock.patch.object(auth, "custom_password", return_value=changed):
            self.assertFalse(auth.check_password(password))
            self.assertTrue(auth.check_password("new system password"))

    def test_primary_exit_changes_default_rate_and_is_scoped_to_owner(self):
        def seed(st):
            st["client_owners"] = {"own": "anna"}
            st["upstreams"] = [{"id": uid, "owner": name, "rate_down": down, "rate_up": up}
                               for uid, name, down, up in (("first", "anna", 100, 50), ("other", "boris", 30, 15),
                                                           ("second", "anna", 200, 80))]
        self.store.mutate(seed)
        req = SimpleNamespace(account="anna", json=lambda: {"primary": True})
        with mock.patch.object(exits, "store", self.store), mock.patch.object(exits.engine, "trigger"):
            self.assertEqual(self.store.peek(Store.group_primary_exits)["anna"]["id"], "first")
            with self.assertRaises(HTTPError) as err:
                exits.edit_upstream(req, "other")
            self.assertEqual(err.exception.code, 403)
            exits.edit_upstream(req, "second")
        st = self.store.snapshot()
        self.assertEqual(Store.group_primary_exits(st)["anna"]["id"], "second")
        mixin = SpeedMixin()
        mixin.clients = [{"public_key": "own", "ip": "10.8.1.2"}]
        mixin.rt = {}
        st["limits"] = {"own": {"rate_down": 250, "rate_up": 25}}
        with mock.patch("app.engine.speed.shaping.plan") as plan:
            mixin.shaping_plan(SimpleNamespace(iface="awg0", key="demo"), st)
        self.assertEqual(plan.call_args.args[2], {"10.8.1.2": {"down": 200, "up": 25}})

    def test_group_client_speed_cannot_exceed_primary_exit_capacity(self):
        pk = "A" * 43 + "="
        self.store.mutate(lambda st: st.update(client_owners={pk: "anna"}, upstreams=[
            {"id": "primary", "owner": "anna", "rate_down": 100, "rate_up": 50},
            {"id": "faster", "owner": "anna", "rate_down": 300, "rate_up": 150},
        ]))
        peer = {"public_key": pk, "enabled": True}
        with (mock.patch.object(clients, "store", self.store),
              mock.patch.object(clients.engine, "clients", [peer]),
              mock.patch.object(clients.engine, "reconcile_soon")):
            for key, invalid in (("rate_down", 101), ("rate_up", 51)):
                with self.assertRaises(HTTPError) as error:
                    clients.put_limits(SimpleNamespace(json=lambda: {key: invalid}), pk)
                self.assertEqual((error.exception.code, error.exception.field), (400, key))
                self.assertNotIn(pk, self.store.snapshot()["limits"])
            clients.put_limits(SimpleNamespace(json=lambda: {"rate_down": 100, "rate_up": 50}), pk)
            self.store.mutate(lambda st: st["upstreams"][0].update(rate_down=80, rate_up=40))
            clients.put_limits(SimpleNamespace(json=lambda: {"quota_gb": 1}), pk)
            saved = self.store.snapshot()["limits"][pk]
            self.assertEqual((saved["rate_down"], saved["rate_up"], saved["quota"]), (100, 50, 1024 ** 3))

    def test_deleting_last_own_exit_preserves_rate_for_the_reserve(self):
        self.store.mutate(lambda st: st["upstreams"].append({
            "id": "mine", "owner": "anna", "rate_down": 100, "rate_up": 50,
        }))
        req = SimpleNamespace(account="anna", json=lambda: {})
        with (mock.patch.object(exits, "store", self.store), mock.patch.object(exits.engine, "trigger"),
              mock.patch.object(exits.engine.traffic, "forget_out")):
            exits.del_upstream(req, "mine")
        self.assertEqual(self.store.peek(Store.group_default_rates)["anna"], {"rate_down": 100, "rate_up": 50})

    def test_group_can_only_tune_own_exit_preference(self):
        self.store.mutate(lambda st: st["upstreams"].extend([
            {"id": "mine", "owner": "anna"}, {"id": "other", "owner": "boris"}, {"id": "sys"},
        ]))
        with mock.patch.object(exits, "store", self.store), mock.patch.object(exits.engine, "trigger"):
            def edit(uid, body, account="anna"):
                return exits.edit_upstream(SimpleNamespace(account=account, json=lambda: body), uid)

            for uid, body, actor in (("other", {"group_preference": "preferred"}, "anna"),
                                     ("mine", {"fallback": "direct"}, "anna"), ("mine", {"owner": "boris"}, "anna"),
                                     ("mine", {"pool_access": None}, "anna"), ("other", {"enabled": False}, "anna"),
                                     ("sys", {"enabled": False}, "anna"), ("mine", {"enabled": "false"}, "anna"),
                                     ("mine", {"group_preference": "unknown"}, "anna"),
                                     ("sys", {"group_preference": "standby"}, None)):
                with self.subTest(uid=uid, body=body):
                    before = self.store.snapshot()
                    with self.assertRaises(HTTPError):
                        edit(uid, body, actor)
                    self.assertEqual(self.store.snapshot(), before)
            edit("mine", {"group_preference": "preferred"})
            self.assertEqual(self.store.peek(lambda st: Store.upstream(st, "mine")["group_preference"]), "preferred")
            edit("mine", {"group_preference": "normal"})
            self.assertNotIn("group_preference", self.store.peek(lambda st: Store.upstream(st, "mine")))
            access = {"scope": "owner", "clients": ["A" * 43 + "="]}
            edit("sys", {"pool_access": access}, None)
            self.assertEqual(self.store.peek(lambda st: Store.upstream(st, "sys")["pool_access"]), access)

    def test_group_exit_quota_can_be_unlimited_but_capacities_are_required(self):
        body = {"name": "My exit", "config": "socks5://203.0.113.20:1080", "rate_down": 100, "rate_up": 50}

        def request(value):
            return SimpleNamespace(account="anna", json=lambda: value)

        with mock.patch.object(exits, "store", self.store), mock.patch.object(exits.engine, "trigger"):
            uid = exits.add_upstream(request(body))["id"]
            for quota in (7, ""):
                exits.edit_upstream(request({"quota_gb": quota}), uid)
                saved = Store.upstream(self.store.snapshot(), uid)
                self.assertEqual(saved["quota"], 7 * 1024 ** 3 if quota else None)
            for update in ({"rate_down": None}, {"rate_up": None}):
                with self.assertRaises(HTTPError) as error:
                    exits.edit_upstream(request(update), uid)
                self.assertEqual(error.exception.field, next(iter(update)))

    def test_delete_exit_requires_an_explicit_choice_and_moves_only_allowed_pins(self):
        def seed(st):
            st["client_owners"] = {"first": "anna", "second": "anna"}
            st["clients"] = {"first": {"fixed_exit": "old"}, "second": {"fixed_exit": "old"}}
            st["upstreams"] = [{"id": "old", "owner": "anna", "name": "Old"},
                               {"id": "new", "owner": "anna", "name": "New"},
                               {"id": "foreign", "owner": "boris", "name": "Foreign"},
                               {"id": "partial", "owner": "anna", "name": "Partial",
                                "pool_access": {"scope": "selected", "clients": ["first"]}}]

        peers = [{"public_key": "first", "name": "First client"}]
        for replacement in ("new", None):
            self.store.mutate(seed)
            with (mock.patch.object(exits, "store", self.store),
                  mock.patch.object(exits.engine, "trigger"),
                  mock.patch.object(exits.engine.traffic, "forget_out"),
                  mock.patch.object(exits.engine, "clients", peers)):
                def req(body, account="anna"):
                    return SimpleNamespace(account=account, json=lambda: body)

                info = exits.get_exit_delete_info(req({}), "old")
                self.assertEqual(info["pins"], [{"key": "first", "name": "First client"}, {"key": "second", "name": "second"}])
                self.assertEqual(info["pin_choices"], [{"id": "new", "name": "New"}])
                with self.assertRaises(HTTPError) as error:
                    exits.get_exit_delete_info(req({}, account="boris"), "old")
                self.assertEqual(error.exception.code, 403)
                before = self.store.snapshot()
                for body, code in (({}, 409), ({"expected_pins": ["first"], "replace_fixed": None}, 409),
                                   ({"replace_fixed": "foreign"}, 400), ({"replace_fixed": "partial"}, 400)):
                    with self.assertRaises(HTTPError) as error:
                        exits.del_upstream(req(body), "old")
                    self.assertEqual(error.exception.code, code)
                    self.assertEqual(self.store.snapshot(), before)
                exits.del_upstream(req({"expected_pins": ["first", "second"], "replace_fixed": replacement}), "old")
                saved = self.store.snapshot()
                self.assertIsNone(Store.upstream(saved, "old"))
                self.assertEqual([c.get("fixed_exit") for c in saved["clients"].values()], [replacement, replacement])

    def test_backup_preserves_pool_access_and_fixed_exit(self):
        from test_api import good_state

        st = good_state()
        pk = next(iter(st["clients"]))
        u = st["upstreams"][0]
        u["pool_access"] = {"scope": "selected", "clients": [pk]}
        st["clients"][pk]["fixed_exit"] = u["id"]
        st["clients"][pk]["fixed_fallback"] = "auto"
        st["routing"]["balance"] = {"on": True, "skip": [u["id"]], "group_loss": 40, "node_guard": False}
        restored = backup.clean_backup_state(st)
        self.assertEqual(restored["upstreams"][0]["pool_access"], u["pool_access"])
        self.assertEqual(restored["clients"][pk]["fixed_exit"], u["id"])
        self.assertEqual(restored["clients"][pk]["fixed_fallback"], "auto")
        self.assertEqual(restored["routing"]["balance"], st["routing"]["balance"])

    def test_quality_settings_merge_without_overwriting_other_routing_options(self):
        stored = {"on": True, "skip": [], "group_samples": 3, "group_load": 75}
        self.store.mutate(lambda st: st["routing"].update(balance=stored))
        with mock.patch.multiple(state, store=self.store, engine=mock.Mock()):
            state.put_settings(SimpleNamespace(json=lambda: {"balance_quality": {"group_loss": 40, "node_guard": False}}))
            state.engine.trigger.assert_called_once_with()
            saved = Store(self.store.path).snapshot()["routing"]
            self.assertEqual(saved["balance"], {**stored, "group_loss": 40, "node_guard": False})
            for value in (0, 101, True, 12.5, "25", None):
                with self.subTest(value=value), self.assertRaises(HTTPError):
                    state.put_settings(SimpleNamespace(json=lambda: {"balance_quality": {"group_loss": value}}))
            with self.assertRaises(HTTPError):
                state.put_settings(SimpleNamespace(json=lambda: {"balance_quality": {"node_guard": "false"}}))
            self.assertEqual(self.store.snapshot()["routing"], saved)

    def test_owner_scope_restore_keeps_membership_when_group_accounts_are_absent(self):
        from test_api import good_state

        source = good_state()
        system_key = next(iter(source["keys"]))
        group_key = "B" * 42 + "A="
        source["keys"][group_key] = source["keys"][system_key]
        source["client_owners"] = {group_key: "anna"}
        source["upstreams"][0]["pool_access"] = {"scope": "owner", "clients": []}
        group_exit = {**source["upstreams"][0], "id": "u000002", "num": 2, "owner": "anna"}
        source["upstreams"].append(group_exit)
        self.store.mutate(lambda st: st.update(source))
        with mock.patch.object(backup, "store", self.store), mock.patch.object(backup.engine, "target", None):
            saved = backup.make_backup()["state"]
        self.assertNotIn("panel_accounts", saved)
        self.assertNotIn("client_owners", saved)
        saved.pop("groups")  # Format used by old backups with owner scopes.
        self.store.mutate(lambda st: backup.restore_state(st, backup.clean_backup_state(saved)))
        self.assertTrue(all(u["pool_access"]["scope"] == "owner" for u in self.store.snapshot()["upstreams"]))

        target = self.enterContext(tempfile.TemporaryDirectory())
        fresh = Store(os.path.join(target, "state.json"))
        fresh.mutate(lambda st: backup.restore_state(st, backup.clean_backup_state(saved)))
        restored = fresh.snapshot()
        self.assertNotIn("pool_access_backup", restored)
        self.assertEqual([u["pool_access"] for u in restored["upstreams"]],
                         [{"scope": "selected", "clients": [system_key]}, {"scope": "selected", "clients": [group_key]}])

    def test_group_backup_restores_ownership_and_routing_without_account_credentials(self):
        from test_api import good_state

        source = good_state()
        pk = "B" * 42 + "A="
        source["client_owners"] = {pk: "anna"}
        first = source["upstreams"][0]
        first.update(owner="anna", verified=True, pool_access={"scope": "owner", "clients": []})
        primary = {**first, "id": "u000002", "num": 2, "rate_down": 80, "rate_up": 20}
        source["upstreams"].append(primary)
        source["clients"][pk] = {"fixed_exit": primary["id"], "fixed_fallback": "auto"}
        auth.create_account("boris", "boris-test-password")

        def seed(st):
            st.update(source)
            st["panel_accounts"]["anna"].update(primary_exit=primary["id"], totp={"secret": "source-secret"})
            st["panel_accounts"]["boris"]["last_rates"] = {"rate_down": 30}
        self.store.mutate(seed)
        with mock.patch.object(backup, "store", self.store), mock.patch.object(backup.engine, "target", None):
            saved = backup.make_backup()["state"]

        self.assertNotIn("panel_accounts", saved)
        self.assertNotIn("client_owners", saved)
        self.assertEqual(saved["groups"], {
            "anna": {"clients": [pk], "exits": [first["id"], primary["id"]], "primary_exit": primary["id"]},
            "boris": {"clients": [], "exits": [], "last_rates": {"rate_down": 30}},
        })
        self.assertNotIn("verified", saved["upstreams"][1])

        def restore(store):
            store.mutate(lambda st: backup.restore_state(st, backup.clean_backup_state(saved)))

        local_credentials = self.store.snapshot()["panel_accounts"]["anna"]
        now = time.time()
        with mock.patch.object(auth, "time", SimpleNamespace(time=lambda: now)):
            session = auth.account_session("anna", local_credentials["generation"])
            restore(self.store)
            self.assertEqual(self.store.snapshot()["panel_accounts"]["anna"], local_credentials)
            self.assertEqual(auth.session_account(session), "anna")
        self.assertTrue(self.store.snapshot()["upstreams"][1]["verified"])

        fresh = Store(os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "state.json"))
        restore(fresh)
        restored = fresh.snapshot()
        self.assertNotIn("groups", restored)
        self.assertEqual(restored["client_owners"], {pk: "anna"})
        self.assertEqual([u["owner"] for u in restored["upstreams"]], ["anna", "anna"])
        self.assertTrue(all(u["pool_access"]["scope"] == "owner" for u in restored["upstreams"]))
        self.assertFalse(Store.pool_allows(restored["upstreams"][1], pk, "boris"))
        self.assertTrue(Store.pool_allows(restored["upstreams"][1], pk, "anna"))
        self.assertNotIn("verified", restored["upstreams"][1])
        self.assertEqual(Store.group_primary_exits(restored)["anna"]["id"], primary["id"])
        self.assertEqual(Store.group_default_rates(restored), {
            "anna": {"rate_down": 80, "rate_up": 20}, "boris": {"rate_down": 30},
        })
        self.assertEqual(restored["clients"][pk]["fixed_exit"], primary["id"])
        self.assertEqual(restored["clients"][pk]["fixed_fallback"], "auto")

        with mock.patch.multiple(auth, store=fresh, _fails={}):
            anna = auth.accounts(None)["accounts"][0]
            self.assertEqual(anna, {"username": "anna", "enabled": False, "totp": False, "needs_password": True})
            req = SimpleNamespace(json=lambda **_: {"username": "anna", "password": "anna-test-password"},
                                  cookie=mock.Mock(), headers={})
            with self.assertRaises(HTTPError):
                auth._login(req, "192.0.2.103")
            with self.assertRaises(HTTPError):
                auth.edit_account(SimpleNamespace(json=lambda: {"enabled": True}), "anna")
            auth.edit_account(SimpleNamespace(json=lambda: {"enabled": True, "password": "anna-test-password"}), "anna")
            self.assertEqual(auth._login(req, "192.0.2.103"), {"ok": True})
            restore(fresh)
            self.assertEqual(auth._login(req, "192.0.2.103"), {"ok": True})

    def test_backup_carries_telegram_bindings_to_another_installation(self):
        from app import tgschedule
        from test_api import good_state

        source = good_state()
        share, = source["shares"]
        pk = source["shares"][share]["pk"]
        source["settings"]["telegram"].update(clients=True, control=True, events={"clients": False},
                                               group_events={"clients": True, "balance": False})

        def seed(st):
            st.update(source, client_owners={pk: "anna"})
            generation = st["panel_accounts"]["anna"]["generation"]
            st["telegram_groups"] = {"anna": {"link": {"chat": "123", "bot": "12345", "lang": "ru",
                                                        "generation": generation, "id": "previous-link"},
                                              "events": {"balance": True}, "invite": {"token": "temporary"}}}
            st["telegram_client_links"] = {"456": {"pk": pk, "tok": share, "lang": "en", "bot": "12345", "t": 123},
                                           "789": {"pk": pk, "tok": "revoked", "bot": "12345"}}

        self.store.mutate(seed)
        scheduler = tgschedule.Scheduler(self.store, SimpleNamespace(telegram_vpn_ready=True), lambda *_: {})
        photo = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aKioAAAAASUVORK5CYII="
        cid = scheduler.create({"text": "Updated config", "accounts": ["anna"], "photo": photo,
                                "mode": "weekly", "anchor": "2027-01-10T12:00"}, now=1)
        scheduler.boot(1000)
        scheduler.create({"text": "Send today", "mode": "now", "accounts": None}, now=1000)
        with mock.patch.object(backup, "store", self.store), mock.patch.object(backup.engine, "target", None):
            saved = backup.make_backup()["state"]
        self.assertNotIn("telegram_groups", saved)
        self.assertNotIn("telegram_client_links", saved)
        self.assertEqual(list(saved["telegram_schedule"]["campaigns"]), [cid])
        self.assertEqual(saved["telegram_schedule"]["campaigns"][cid]["photo"], photo)
        self.assertNotIn("startup", saved["telegram_schedule"])
        self.assertEqual(saved["telegram_bindings"]["groups"], {
            "anna": {"chat": "123", "lang": "ru", "events": {"balance": True}},
        })
        self.assertEqual(set(saved["telegram_bindings"]["clients"]), {"456"})

        fresh = Store(os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "state.json"))
        clean = backup.clean_backup_state(saved)
        fresh.mutate(lambda st: backup.restore_state(st, clean))
        st = fresh.snapshot()
        self.assertFalse(notify.cfg_of(st)["events"]["clients"])
        self.assertTrue(notify.cfg_of(st)["group_events"]["clients"])
        self.assertFalse(notify.cfg_of(st)["group_events"]["balance"])
        self.assertEqual(st["telegram_client_links"]["456"]["tok"], share)
        restored = tgschedule.Scheduler(fresh, SimpleNamespace(telegram_vpn_ready=True), lambda *_: {})
        self.assertEqual(st["telegram_schedule"]["campaigns"][cid]["status"], "paused")
        self.assertFalse(restored.tick(2_000_000_000))
        with self.assertRaises(HTTPError):
            restored.resume(cid)
        self.assertIsNone(tggroups.binding(st, "anna", notify.cfg_of(st)))
        with mock.patch.object(auth, "store", fresh):
            auth.edit_account(SimpleNamespace(json=lambda: {"password": "anna-new-password", "enabled": True}), "anna")
        st = fresh.snapshot()
        self.assertEqual(tggroups.binding(st, "anna", notify.cfg_of(st)), "123")
        self.assertNotEqual(st["telegram_groups"]["anna"]["link"]["id"], "previous-link")
        restored.resume(cid)
        job = fresh.snapshot()["telegram_schedule"]["campaigns"][cid]
        self.assertEqual(job["status"], "active")
        self.assertEqual(job["generations"], {"anna": st["panel_accounts"]["anna"]["generation"]})

        saved["settings"]["telegram"]["token"] = "54321:" + "a" * 35
        other_bot = backup.clean_backup_state(saved)["telegram_bindings"]
        self.assertEqual(other_bot, {"groups": {"anna": {"events": {"balance": True}}}, "clients": {}})

    def test_telegram_group_menu_uses_live_group_permissions(self):
        chat = {"id": 123, "type": "private"}
        cfg = notify.defaults() | {"enabled": True, "control": True, "token": "12345:t", "chat_id": "123", "_groups": True}

        def seed(st):
            st["settings"]["telegram"] = cfg
            st["panel_accounts"]["anna"]["allow_no_exit"] = True
            st["client_owners"] = {"own": "anna", "other": "boris"}
            group = st["panel_accounts"]["anna"]
            st["telegram_groups"] = {"anna": {"link": {"chat": "123", "bot": "12345", "lang": "ru",
                                                        "id": "linked", "generation": group["generation"]}}}

        self.store.mutate(seed)
        self.enterContext(mock.patch.object(telegram, "store", self.store))
        self.enterContext(mock.patch.object(telegram.engine, "clients", [
            {"public_key": "own", "name": "Private laptop", "has_config": True},
            {"public_key": "other", "name": "Foreign client"},
        ]))
        traffic = {"own": [tgbot.GB, 2 * tgbot.GB], "other": [4 * tgbot.GB, 5 * tgbot.GB]}
        self.enterContext(mock.patch.object(telegram.engine.traffic, "total", side_effect=traffic.__getitem__))
        self.enterContext(mock.patch.object(notify, "_call", return_value={}))
        self.enterContext(mock.patch.object(telegram.bot, "_st", {}))
        self.enterContext(mock.patch.object(telegram.bot, "_panel_msgs", []))
        self.enterContext(mock.patch.object(telegram.bot, "_save"))
        sent = self.enterContext(mock.patch.object(notify, "send_photo", return_value={"message_id": 5}))
        controller = type(telegram.bot.group_control)(telegram._group_identity, telegram._group_bot_ops)
        with (mock.patch.object(telegram.bot, "group_control", controller),
              mock.patch("app.tgcontrol.GroupMenu._card", return_value=b"png") as draw):
            telegram.bot.handle({"message": {"chat": chat, "text": "/group", "from": {"id": 123}}}, cfg)
        self.assertIn("Моя группа", sent.call_args.args[3])
        draw.assert_called_once_with("ru", "group", {"clients": 1, "online": 0, "exits": (0, 0),
                                                     "pending": 0, "disabled": 0, "bytes": 3 * tgbot.GB})
        buttons = sent.call_args.kwargs["markup"]["inline_keyboard"]
        self.assertEqual([b["callback_data"] for row in buttons for b in row],
                         ["g:cl:0", "g:add", "g:ex", "g:pn", "g:m", "g:mo:now", "g:top:now", "g:as_system"])
        menu, scoped = controller.menu_for(chat, {"id": 123}, cfg)
        with (mock.patch.object(menu, "_card", return_value=None), mock.patch.object(menu, "_show") as fallback):
            menu.show_menu(scoped)
        self.assertIn("Трафик группы: 3 ГБ", fallback.call_args.args[1])
        query = {"id": "clients", "data": "g:cl:0", "from": {"id": 123},
                 "message": {"chat": chat, "message_id": 5, "photo": [{"file_id": "group-card"}]}}
        with (mock.patch.object(telegram.bot, "group_control", controller),
              mock.patch.object(notify, "edit_photo", return_value={"message_id": 5}) as edit,
              mock.patch("app.tgcontrol.GroupMenu._card", return_value=b"png") as draw):
            telegram.bot.handle({"callback_query": query}, cfg)
        draw.assert_called_once_with("ru", "clients", {"total": 1, "online": 0, "disabled": 1})
        client_buttons = edit.call_args.args[5]["inline_keyboard"]
        callbacks = [b["callback_data"] for row in client_buttons for b in row]
        self.assertIn("g:c:own", callbacks)
        self.assertNotIn("g:c:other", callbacks)

        with (mock.patch.object(telegram.bot, "group_control", controller),
              mock.patch.object(telegram.engine.traffic, "scoped_month", return_value=([0, 0], {}, True)) as month,
              mock.patch.object(telegram.engine.traffic, "month", return_value=[tgbot.GB, 2 * tgbot.GB]) as by_client,
              mock.patch.object(notify, "edit_photo", return_value={"message_id": 5}) as edit,
              mock.patch.object(notify, "send", return_value={"message_id": 6}) as report,
              mock.patch("app.tgcontrol.month_key", return_value="2027-01")):
            telegram.bot.handle({"message": {"chat": chat, "text": "/month prev", "from": {"id": 123}}}, cfg)
            keys, period = month.call_args.args
            self.assertEqual(list(keys), ["own"])
            self.assertEqual(period, "2026-12")
            self.assertIn("декабрь 2026", sent.call_args.args[3])
            commands = {b["callback_data"] for row in sent.call_args.kwargs["markup"]["inline_keyboard"] for b in row}
            self.assertIn("g:mc:prev:0", commands)

            query["data"] = "g:mc:prev:0"
            telegram.bot.handle({"callback_query": query}, cfg)
            by_client.assert_called_once_with("own", "2026-12")
            self.assertTrue(edit.call_args.args[3].startswith(b"\x89PNG"))
            listing = edit.call_args.args[5]["inline_keyboard"]
            self.assertIn("Private laptop", str(listing))
            self.assertNotIn("Foreign client", str(listing))
            detail = listing[0][0]["callback_data"]
            query.update(data=detail)
            telegram.bot.handle({"callback_query": query}, cfg)
            self.assertIn("Private laptop", edit.call_args.args[4])
            keys, period = month.call_args.args
            self.assertEqual(list(keys), ["own"])
            self.assertEqual(period, "2026-12")

            with (mock.patch.object(clients, "user_config", return_value={"conf": "example"}) as config,
                  mock.patch.object(notify, "send_document") as send_file):
                query.update(data="g:cfg:own", message={"chat": chat, "message_id": 5, "photo": [{}]})
                telegram.bot.handle({"callback_query": query}, cfg)
                config.assert_not_called()
                send_file.assert_not_called()
                self.assertIn("Клиенты", report.call_args.args[2])
                query.update(data="g:cf:own", message={"chat": chat, "message_id": 6})
                telegram.bot.handle({"callback_query": query}, cfg)
                self.assertEqual(config.call_args.args[0].account, "anna")
                self.assertEqual(config.call_args.args[1], "own")
                send_file.assert_called_once()

        ops = telegram._group_bot_ops("anna", "123", "linked", cfg["token"])
        with mock.patch.object(clients, "add_user", return_value={"public_key": "new"}) as add:
            self.assertEqual(ops.add_client("Test laptop"), "new")
            self.assertEqual(add.call_args.args[0].account, "anna")
        with mock.patch.object(clients, "user_config") as config:
            with self.assertRaises(HTTPError):
                ops.client_config("other")
            config.assert_not_called()
            with self.assertRaises(HTTPError):
                ops.client_month("other", "2026-12", "ru")
            auth.edit_account(SimpleNamespace(json=lambda: {"enabled": False}), "anna")
            with self.assertRaises(HTTPError):
                ops.client_config("own")
            config.assert_not_called()

    def test_one_private_telegram_chat_switches_roles_and_commands_without_expanding_group_access(self):
        from tests.test_v19 import FakeTG

        chat = {"id": 123, "type": "private"}
        cfg = notify.defaults() | {"enabled": True, "control": True, "token": "12345:t", "chat_id": "123", "_groups": True}
        customers = [{"public_key": "own", "name": "Private laptop", "enabled": True},
                     {"public_key": "other", "name": "Foreign client", "enabled": True}]

        def seed(st):
            st["settings"]["telegram"] = cfg
            st["client_owners"] = {"own": "anna", "other": "boris"}
            generation = st["panel_accounts"]["anna"]["generation"]
            st["telegram_groups"] = {"anna": {"link": {"chat": "123", "bot": "12345", "lang": "ru",
                                                        "id": "linked", "generation": generation}}}

        self.store.mutate(seed)
        self.enterContext(mock.patch.object(telegram, "store", self.store))
        self.enterContext(mock.patch.object(telegram.engine, "clients", customers))
        self.enterContext(mock.patch.object(tgbot.Bot, "_save"))
        self.enterContext(mock.patch.object(tgbot.Bot, "_card", return_value=b"png"))
        tg = FakeTG()
        self.enterContext(mock.patch.object(notify, "_post", tg))
        ops = SimpleNamespace(panel=dict, clients=lambda: customers, traffic_month=lambda pk: 0, send_backup=mock.Mock())
        with mock.patch.object(tgbot.Bot, "_load", return_value={}):
            bot = tgbot.Bot(self.store, ops)
        bot.group_control = type(telegram.bot.group_control)(telegram._group_identity, telegram._group_bot_ops)
        bot._menu_info = lambda: {"host": "example.net", "exits": (0, 0), "version": "test", "clients": 2,
                                  "online": 0, "bytes": 0}

        def command(text):
            bot.handle({"message": {"chat": chat, "text": text, "from": {"id": 123}}}, cfg)

        def press(data, mid, sender=123):
            bot.handle({"callback_query": {"id": "switch", "data": data, "from": {"id": sender},
                                           "message": {"chat": chat, "message_id": mid}}}, cfg)

        def buttons():
            return {b.get("callback_data") for row in tg.screen()["reply_markup"]["inline_keyboard"] for b in row}

        command("/system")
        system_id = tg.next_id
        self.assertIn("as_group", buttons())
        press("as_group", system_id, sender=456)
        self.assertFalse(bot._group_selected(cfg))
        press("as_group", system_id)
        self.assertTrue(bot._group_selected(cfg))
        self.assertIn("g:as_system", buttons())
        self.assertEqual(tg.last("deleteMessage")["message_id"], system_id)
        bot._st["cmds"] = f'v2|{cfg["token"][:12]}|{cfg["lang"]}|{cfg["chat_id"]}|group'
        bot._set_commands(cfg)
        menu = tg.last("setMyCommands")
        self.assertEqual(menu["scope"], {"type": "chat", "chat_id": 123})
        self.assertEqual([item["command"] for item in menu["commands"]],
                         ["group", "clients", "add", "exits", "month", "top", "panel", "help"])

        command("/clients")
        self.assertIn("g:c:own", buttons())
        self.assertNotIn("c:other", buttons())
        self.assertNotIn("g:c:other", buttons())
        press("bk", system_id)
        self.assertNotIn("/system", tg.last("answerCallbackQuery")["text"])
        command("/backup")
        ops.send_backup.assert_not_called()

        command("/group")
        group_id = tg.next_id
        press("g:as_system", group_id)
        self.assertFalse(bot._group_selected(cfg))
        self.assertEqual(tg.last("deleteMessage")["message_id"], group_id)
        command("/clients")
        self.assertIn("c:other", buttons())

        command("/group")
        prior_group_id = tg.next_id
        tggroups.unlink(self.store, "anna", self.store.peek(lambda st: st["panel_accounts"]["anna"]["generation"]))
        press("g:cl:0", prior_group_id)
        self.assertIn("expired", tg.last("answerCallbackQuery")["text"])
        command("/clients")
        self.assertIn("/start", tg.last("sendMessage")["text"])
        self.assertNotIn("/system", tg.last("sendMessage")["text"])
        self.assertTrue(bot._group_selected(cfg))
        bot._set_commands(cfg)
        self.assertEqual([item["command"] for item in tg.last("setMyCommands")["commands"]], ["start", "group"])
        command("/start")
        self.assertFalse(bot._group_selected(cfg))
        self.assertNotIn("as_group", buttons())

    def test_group_bot_rechecks_history_owner_without_holding_engine_lock(self):
        auth.create_account("boris", "boris-test-password")
        auth.create_account("vera", "vera-test-password")
        cfg = notify.defaults() | {"enabled": True, "control": True, "token": "12345:t", "chat_id": "123"}

        def seed(st):
            st["settings"]["telegram"] = cfg
            st["upstreams"] = [{"id": "test", "num": 1, "name": "Exit", "owner": "boris", "shared_groups": ["anna"]}]
            generation = st["panel_accounts"]["anna"]["generation"]
            st["telegram_groups"] = {"anna": {"link": {"chat": "123", "bot": "12345",
                                                        "id": "linked", "generation": generation}}}

        self.store.mutate(seed)
        self.enterContext(mock.patch.object(telegram, "store", self.store))
        ops = telegram._group_bot_ops("anna", "123", "linked", cfg["token"])

        def transfer():
            if not telegram.engine.lock.acquire(timeout=1):
                self.fail("history read blocked the routing engine")
            try:
                self.store.mutate(lambda st: Store.upstream(st, "test").update(owner="vera"))
            finally:
                telegram.engine.lock.release()

        def read(ids, owner, now):
            self.assertEqual((ids, owner), (["test"], "boris"))
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(transfer).result()
            return {"exits": {"test": [{"checks": [1, 0, 0]}]}}

        with mock.patch.object(telegram.engine.exit_availability, "last_hour", side_effect=read) as history:
            with self.assertRaises(HTTPError) as error:
                ops.exit_quality("test")
            history.assert_called_once()
            self.assertEqual(error.exception.code, 403)

    def test_group_bot_exit_quality_and_delegation_use_the_same_access_as_the_panel(self):
        from tests.test_v124 import FileTG

        auth.create_account("boris", "boris-test-password")
        auth.create_account("vera", "vera-test-password")
        cfg = notify.defaults() | {"enabled": True, "control": True, "token": "12345:t", "chat_id": "123", "_groups": True}

        def seed(st):
            st["settings"]["telegram"] = cfg
            st["upstreams"] = [
                {"id": "own", "num": 1, "name": "Frankfurt", "owner": "anna", "rate_up": 80, "rate_down": 200},
                {"id": "shared", "num": 2, "name": "Amsterdam", "owner": "boris", "shared_groups": ["anna"]},
                {"id": "hidden", "num": 3, "name": "Hidden exit", "owner": "boris"},
            ]
            generation = st["panel_accounts"]["anna"]["generation"]
            st["telegram_groups"] = {"anna": {"link": {"chat": "123", "bot": "12345", "lang": "ru",
                                                        "id": "linked", "generation": generation}}}

        self.store.mutate(seed)
        self.enterContext(mock.patch.object(telegram, "store", self.store))
        self.enterContext(mock.patch.object(exits, "store", self.store))
        self.enterContext(mock.patch.object(telegram.engine, "event"))
        self.enterContext(mock.patch.object(telegram.engine, "target", SimpleNamespace(exists=True)))
        self.enterContext(mock.patch.object(telegram.engine, "health", {
            "shared": {"group_quality": "lossy", "group_latency_ms": 71, "path_probe": {"tls": [2, 2], "latency_ms": 71,
                        "udp": [[2, 3], [3, 3]]}, "icmp_probe": {"endpoint": [3, 4], "endpoint_loss_pct": 25}},
        }))
        self.enterContext(mock.patch.object(telegram.engine, "exit_availability", SimpleNamespace(
            last_hour=lambda ids, owner, now: {"exits": {ids[0]: [{"checks": [1, 0, 0]}, {"aggregated": [0, 1, 0]}]}},
        )))
        self.enterContext(mock.patch.object(telegram.engine, "acct_state", "ok"))
        self.enterContext(mock.patch.object(telegram.engine.traffic, "out_used", return_value=tgbot.GB))
        tg = FileTG()
        self.enterContext(mock.patch.object(notify, "_post", tg))
        self.enterContext(mock.patch.object(telegram.bot, "_st", {}))
        self.enterContext(mock.patch.object(telegram.bot, "_panel_msgs", []))
        self.enterContext(mock.patch.object(telegram.bot, "_save"))
        controller = type(telegram.bot.group_control)(telegram._group_identity, telegram._group_bot_ops)
        self.enterContext(mock.patch.object(telegram.bot, "group_control", controller))
        chat = {"id": 123, "type": "private"}
        sender = {"id": 123}

        def press(data, mid=None):
            mid = menu._panel_msgs[0] if mid is None else mid
            telegram.bot.handle({"callback_query": {"id": "callback", "data": "g:" + data, "from": sender,
                                                    "message": {"chat": chat, "message_id": mid}}}, cfg)

        telegram.bot.handle({"message": {"chat": chat, "text": "/group", "from": sender}}, cfg)
        menu, scoped = controller.menu_for(chat, sender, cfg)
        press("ex")
        self.assertIn("g:eo:own", str(tg.screen()["reply_markup"]))
        self.assertIn("g:eo:shared", str(tg.screen()["reply_markup"]))
        self.assertNotIn("hidden", str(tg.screen()["reply_markup"]))
        press("eo:shared")
        self.assertTrue(tg.last("editMessageMedia")["file"].startswith(b"\x89PNG"))
        delegated_buttons = str(tg.screen()["reply_markup"])
        self.assertIn("g:eq:shared", delegated_buttons)
        self.assertIn("g:gd:shared", delegated_buttons)
        self.assertNotIn("g:ea:shared", delegated_buttons)
        press("eq:shared")
        self.assertTrue(tg.last("editMessageMedia")["file"].startswith(b"\x89PNG"))
        quality = tg.screen()["text"]
        self.assertIn("ICMP · 3/4", quality)
        self.assertIn("TLS · 2/2 · 71 мс", quality)
        self.assertIn("UDP · 5/6", quality)
        self.assertIn("🟩 В норме", quality)
        self.assertIn("🟨 Есть замечания", quality)

        ops = telegram._group_bot_ops("anna", "123", "linked", cfg["token"])
        with self.assertRaises(HTTPError):
            ops.exit_quality("hidden")
        with (mock.patch.object(telegram.engine, "store", self.store),
              mock.patch.object(telegram.engine, "resolve", return_value="direct")):
            self.assertFalse(ops.probe("up:shared")["ok"])
            with self.assertRaises(HTTPError):
                ops.probe("up:hidden")
        with self.assertRaises(HTTPError):
            ops.exit_sharing("shared")
        press("ea:own")
        press("eg:own")
        telegram.bot.handle({"message": {"chat": chat, "text": "vera", "from": sender,
                                         "reply_to_message": {"message_id": menu._ask["msg"]}}}, cfg)
        self.assertEqual(ops.exit_sharing("own")["groups"], ["vera"])
        press("er:own:vera")
        markup = tg.screen()["reply_markup"]["inline_keyboard"]
        confirm = markup[0][0]["callback_data"].removeprefix("g:")
        self.assertTrue(confirm.startswith("ec:"))
        self.assertEqual(ops.exit_sharing("own")["groups"], ["vera"])
        with mock.patch.object(tgbot.time, "monotonic", return_value=menu._revoke[-1]):
            with self.assertRaises(tgbot.BotError):
                menu.revoke_share(scoped, confirm.removeprefix("ec:"), {"message_id": menu._panel_msgs[0]})
        self.assertEqual(ops.exit_sharing("own")["groups"], ["vera"])
        press("er:own:vera")
        confirm = tg.screen()["reply_markup"]["inline_keyboard"][0][0]["callback_data"].removeprefix("g:")
        press(confirm)
        self.assertEqual(ops.exit_sharing("own")["groups"], [])
        action = tggroups.GroupNotifications._buttons("exit", ("shared", "boris", "unavailable", None), "linked", "ru")
        data = action["inline_keyboard"][0][0]["callback_data"].removeprefix("g:")
        press(data, mid=100)
        self.assertIn("TLS · 2/2 · 71 мс", tg.last("sendPhoto")["caption"])
        self.store.mutate(lambda st: Store.upstream(st, "shared").update(shared_groups=[]))
        press(data, mid=100)
        self.assertEqual(tg.last("sendMessage")["text"], tgbot.tr("ru", "gone_exit"))

    def test_startup_clients_require_live_access_a_current_share_and_the_same_bot(self):
        cfg = notify.defaults() | {"enabled": True, "token": "12345:test"}
        now = time.time()
        state = {
            "shares": {pk + "-link": {"pk": pk} for pk in ("valid", "expired", "disabled", "wrong-bot")},
            "limits": {"expired": {"expires": now}},
        }
        links = {
            str(index): {"pk": pk, "tok": pk + "-link", "bot": "99" if pk == "wrong-bot" else "12345"}
            for index, pk in enumerate(("valid", "expired", "disabled", "wrong-bot", "revoked"), 1)
        }
        live = [{"public_key": link["pk"], "enabled": link["pk"] != "disabled"} for link in links.values()]
        with (mock.patch.object(telegram.engine, "clients", live),
              mock.patch.object(telegram.bot, "client_links", return_value=links)):
            targets = telegram._client_targets(state, cfg)
            self.assertEqual(set(targets), {"1"})
            self.assertEqual(targets["1"].chat, "1")
            state["shares"]["new-link"] = {"pk": "valid"}
            links["1"]["tok"] = "new-link"
            self.assertNotEqual(telegram._client_targets(state, cfg)["1"].binding, targets["1"].binding)

    def test_group_backup_rejects_conflicting_assignments(self):
        from test_api import good_state

        source = good_state()
        uid = source["upstreams"][0]["id"]
        pk = next(iter(source["keys"]))
        source["groups"] = {"anna": {"clients": [pk], "exits": [uid]}}
        for name, group in (
            ("boris", {"clients": [pk], "exits": []}),
            ("boris", {"clients": [], "exits": [uid]}),
            ("boris", {"clients": [], "exits": ["missing"]}),
            ("boris", {"clients": [], "exits": [], "primary_exit": uid}),
            (auth.SYSTEM_ACCOUNT, {"clients": [], "exits": []}),
        ):
            with self.subTest(name=name, group=group), self.assertRaises(HTTPError):
                invalid = copy.deepcopy(source)
                invalid["groups"][name] = group
                backup.clean_backup_state(invalid)

    def test_client_pin_uses_own_exit_and_preserves_original_policy(self):
        pk = "A" * 43 + "="
        self.store.mutate(lambda st: st.update(
            client_owners={pk: "anna"},
            clients={pk: {"note": "keep", "outbound": "direct", "rules_mode": "inherit"}},
            upstreams=[{"id": "mine", "owner": "anna"}, {"id": "other", "owner": "boris"}, {"id": "system"}],
        ))
        with (mock.patch.object(clients, "store", self.store), mock.patch.object(clients.engine, "trigger")):
            def pin(uid, account):
                clients.put_client(SimpleNamespace(account=account, json=lambda: {"fixed_exit": uid}), pk)

            for uid, account in (("other", "anna"), ("system", "anna"), ("mine", None), ([], "anna")):
                with self.subTest(uid=uid, account=account), self.assertRaises(HTTPError):
                    pin(uid, account)
            pin("mine", "anna")
            self.assertEqual(self.store.snapshot()["clients"][pk]["fixed_exit"], "mine")
            self.assertEqual(self.store.snapshot()["clients"][pk]["fixed_fallback"], "auto")
            invalid = SimpleNamespace(account="anna", json=lambda: {"fixed_fallback": "direct"})
            with self.assertRaises(HTTPError) as error:
                clients.put_client(invalid, pk)
            self.assertEqual(error.exception.field, "fixed_fallback")
            block = SimpleNamespace(account="anna", json=lambda: {"fixed_fallback": "block"})
            clients.put_client(block, pk)
            self.assertEqual(self.store.snapshot()["clients"][pk]["fixed_fallback"], "block")
            pin("system", None)
            self.assertEqual(self.store.snapshot()["clients"][pk]["fixed_exit"], "system")
            pin(None, "anna")
        restored = self.store.snapshot()["clients"][pk]
        self.assertEqual((restored["note"], restored["outbound"], restored["rules_mode"]), ("keep", "direct", "inherit"))
        self.assertNotIn("fixed_exit", restored)
        self.assertNotIn("fixed_fallback", restored)

    def test_group_exit_overview_shows_only_allowed_exits_and_public_metadata(self):
        st = self.store.snapshot()
        st["client_owners"] = {"peer": "anna", "another": "boris"}
        selected = lambda pk: {"scope": "selected", "clients": [pk]}
        st["upstreams"] = [
            {"id": "shared", "num": 1, "name": "Shared", "config": "sensitive", "rate_down": 50,
             "rate_up": 10, "quota": 100, "owner": "boris", "verified": True},
            {"id": "private", "num": 2, "name": "Hidden", "pool_access": selected("another")},
            {"id": "mine", "num": 3, "name": "Selected", "pool_access": selected("peer")},
            {"id": "skip", "num": 4, "name": "Excluded"},
            {"id": "pending", "num": 5, "owner": "anna", "name": "Pending", "quota": 150},
        ]
        st["routing"]["balance"] = {"skip": ["skip"]}
        health = {"shared": {"healthy": True, "group_quality": "slow", "group_latency_ms": 180},
                  "pending": {"healthy": True}}
        recent = {
            "peer": ["shared", "mine"],
            "another": ["shared", "private"],
            "system-client": ["shared"],
            "hidden-client": ["private", "skip", "direct"],
        }
        with (mock.patch.object(state.engine, "rt", {"shared": object(), "pending": object()}),
              mock.patch.object(state.engine, "health", health),
              mock.patch.object(state.engine, "recent_client_exits", recent),
              mock.patch.object(state.engine, "acct_state", "ok"),
              mock.patch.object(state.engine.balancer, "rate", return_value=[125000, 625000]),
              mock.patch.object(state.engine.traffic, "out_used", return_value=115)):
            rows, active = state._visible_group_exits(st, "anna")
            with mock.patch.object(state.engine, "acct_state", "off"):
                without_accounting, unknown = state._visible_group_exits(st, "anna")
            health["shared"].update(group_quality="stable", probe_issues=["udp"], path_probe={"udp": [[2, 3], [3, 3]]})
            latest, _ = state._visible_group_exits(st, "anna")
        self.assertEqual(active, 3)
        self.assertIsNone(unknown)
        self.assertEqual(rows, [
            {"name": "Shared", "scope": "pool", "status": "slow", "rate_down": 50, "rate_up": 10, "quota": 100,
             "remaining": 0, "speed": [125000, 625000], "active_clients": 3, "latency_ms": 180},
            {"name": "Selected", "scope": "key", "status": "unavailable", "rate_down": None, "rate_up": None, "quota": None,
             "remaining": None, "speed": None, "active_clients": 1, "latency_ms": None},
            {"name": "Pending", "scope": "own", "status": "checking", "rate_down": None, "rate_up": None, "quota": 150,
             "remaining": 35, "speed": None, "active_clients": 0, "latency_ms": None},
        ])
        self.assertEqual(without_accounting[0], {**rows[0], "remaining": None, "speed": None, "active_clients": None})
        self.assertEqual(without_accounting[1], {**rows[1], "active_clients": None})
        self.assertEqual(without_accounting[2], {**rows[2], "remaining": None, "active_clients": None})
        self.assertEqual(latest[0], {**rows[0], "status": "available"})

    def test_group_journal_rejects_invalid_page_or_snapshot(self):
        req = SimpleNamespace(account="anna")
        for page, snapshot in (("0", "0"), ("1", "invalid"), ("1", "1")):
            with self.subTest(page=page, snapshot=snapshot):
                with self.assertRaises(HTTPError) as err:
                    state.balance_history(req, page, snapshot)
                self.assertEqual(err.exception.code, 400)

    def test_exit_quality_and_history_are_limited_to_owned_and_delegated_exits(self):
        st = self.store.snapshot()
        st["client_owners"] = {"peer": "anna", "other": "boris"}
        st["upstreams"] = [
            {"id": "public", "name": "Current public name", "owner": "boris"},
            {"id": "hidden", "name": "Hidden", "owner": "boris",
             "pool_access": {"scope": "selected", "clients": ["other"]}},
            {"id": "own", "name": "Own exit", "owner": "anna"},
            {"id": "delegated", "name": "Delegated exit", "owner": "boris", "shared_groups": ["anna"]},
        ]
        now = int(time.time())
        event = {"at": now, "exit": "public", "name": "Old public name", "owner": "boris",
                 "signal": "path", "status": "lossy", "previous": "stable", "probe": {"udp_loss_pct": 33}}
        e = Engine(self.store)
        e.exit_journal.append([event, {**event, "exit": "own"}, {**event, "exit": "hidden"},
                               {**event, "exit": "own", "owner": "anna"}, {**event, "exit": "delegated"},
                               {**event, "exit": "delegated", "owner": "anna"}], now)
        e.exit_availability.record([(now, "own", "anna", (1, 1, 1, 2)),
                                    (now, "own", "boris", (0, 0, 3, 0)),
                                    (now, "delegated", "boris", (1, 1, 2, 0)),
                                    (now, "delegated", "anna", (0, 0, 3, 0))], now)
        self.assertEqual([u["id"] for u in state._quality_exits(st, "anna")], ["own", "delegated"])
        self.assertEqual([u["id"] for u in state._quality_exits(st, None)], ["public", "hidden", "own", "delegated"])
        with (mock.patch.object(state, "engine", e), mock.patch.object(state.store, "snapshot", return_value=st),
              mock.patch.object(state.time, "time", return_value=now)):
            group = state.exit_history(SimpleNamespace(account="anna"), "1", "0")["rows"]
            system = state.exit_history(SimpleNamespace(), "1", "0")["rows"]
            user = SimpleNamespace(account="anna", headers={"X-AWGR-Exit": "public"})
            self.assertEqual(state.exit_history(user, "1", "0")["rows"], [])
            self.assertEqual(state.exit_availability(user, "own", "hour")["cells"][-1], [1, 1, 1, 2])
            self.assertEqual(state.exit_availability(user, "delegated", "hour")["cells"][-1], [1, 1, 2, 0])
            self.assertEqual(state.exit_availability(SimpleNamespace(), "own", "hour")["cells"][-1], [1, 1, 3, 2])
            preview = state.exit_availability_preview(user)["exits"]
            self.assertEqual(list(preview), ["own", "delegated"])
            self.assertEqual(preview["own"][-1]["aggregated"], [0, 1, 0])
            self.assertEqual(preview["delegated"][-1]["aggregated"], [0, 1, 0])
            self.assertEqual(state.exit_availability_preview(SimpleNamespace()), {})
            with self.assertRaises(HTTPError) as err:
                state.exit_availability(user, "public", "hour")
            self.assertEqual(err.exception.code, 404)
            stamp = str(now // 150 * 150)
            self.assertEqual([r["state"] for r in state.exit_availability_details(user, "own", "hour", stamp)], [2])
            self.assertEqual([r["state"] for r in state.exit_availability_details(user, "delegated", "hour", stamp)], [2])
            self.assertEqual({r["state"] for r in state.exit_availability_details(SimpleNamespace(), "own", "hour", stamp)},
                             {2, 3})
            with self.assertRaises(HTTPError) as err:
                state.exit_availability_details(user, "public", "hour", stamp)
            self.assertEqual(err.exception.code, 404)
            with self.assertRaises(HTTPError) as err:
                state.exit_availability_details(user, "own", "hour", str(int(stamp) + 1))
            self.assertEqual(err.exception.code, 400)
        self.assertEqual([(r["name"], r["scope"]) for r in group], [("Delegated exit", "shared"), ("Own exit", "own")])
        self.assertEqual(group[0]["probe"], {"udp_loss_pct": 33})
        self.assertNotIn("owner", group[0])
        self.assertNotIn("exit", group[0])
        self.assertEqual(len(system), 6)

    def test_quality_history_uses_the_same_latency_threshold_for_both_roles(self):
        st = self.store.snapshot()
        with mock.patch.object(state.store, "snapshot", return_value=st):
            for account in (None, "anna"):
                self.assertEqual(state._state_view(account)["exit_latency_threshold"],
                                 balance.GROUP_DEFAULTS["group_latency"])
            st["routing"]["balance"] = {**(st["routing"].get("balance") or {}), "group_latency": 187}
            for account in (None, "anna"):
                self.assertEqual(state._state_view(account)["exit_latency_threshold"], 187)

    def test_group_journal_shows_own_events_and_redacts_guest_details(self):
        st = self.store.snapshot()
        st["client_owners"] = {"own": "anna", "guest": "boris", "moved": "boris"}
        st["upstreams"] = [
            {"id": "mine", "name": "My exit", "owner": "anna", "enabled": False},
            {"id": "shared", "name": "Public exit", "owner": "boris", "enabled": False},
            {"id": "private", "name": "Private exit", "owner": "boris", "enabled": False,
             "pool_access": {"scope": "owner", "clients": []}},
        ]
        now = int(time.time())
        base = {"at": now, "group": "anna", "client": "own", "client_name": "My phone",
                "status": "failed", "reason": "sustained_load", "from": "mine", "from_name": "My exit",
                "from_owner": "anna", "to": "shared", "to_name": "Old private name", "to_owner": "boris",
                "source_load_pct": 92, "threshold_pct": 85, "error": "private error", "candidates": ["private"]}
        guest = {**base, "group": "boris", "client": "guest", "client_name": "Secret laptop",
                 "status": "applied", "from": "private", "from_name": "Private exit", "from_owner": "boris",
                 "to": "mine", "to_name": "My exit", "to_owner": "anna"}
        moved = {**base, "client": "moved", "from": None, "from_owner": None}
        unrelated = {**guest, "to": "shared", "to_owner": "boris"}
        engine = Engine(self.store)
        engine.balance_journal.append([base, guest, moved, unrelated], now)
        with (mock.patch.object(state, "engine", engine),
              mock.patch.object(state.store, "snapshot", return_value=st)):
            recent = state._balance_overview(st, "anna")["recent"]
            self.assertEqual(state._balance_overview(st, None)["recent"], [unrelated, moved, guest, base])
            self.assertEqual(state.balance_history(SimpleNamespace(account="anna"), "1", "0")["rows"], recent)
            self.assertEqual(state.balance_history(SimpleNamespace(), "1", "0")["rows"], [unrelated, moved, guest, base])
        self.assertEqual(recent, [
            {"at": now, "status": "applied", "reason": "sustained_load", "from": True, "to": True,
             "to_name": "My exit", "to_scope": "own"},
            {"at": now, "status": "failed", "reason": "sustained_load", "client": "own", "client_name": "My phone",
             "from": True, "from_name": "My exit", "from_scope": "own",
             "to": True, "to_name": "Public exit", "to_scope": "pool",
             "source_load_pct": 92, "threshold_pct": 85},
        ])
        st["upstreams"][1]["shared_groups"] = ["anna"]
        with (mock.patch.object(state, "engine", engine),
              mock.patch.object(state.store, "snapshot", return_value=st)):
            delegated = [recent[0], {**recent[1], "to_scope": "shared"}]
            self.assertEqual(state._balance_overview(st, "anna")["recent"], delegated)
            self.assertEqual(state.balance_history(SimpleNamespace(account="anna"), "1", "0")["rows"], delegated)

    def test_group_client_traffic_does_not_disclose_other_groups_exit_ids(self):
        def seed(st):
            st["client_owners"] = {"peer": "anna", "another": "boris"}
            st["upstreams"] = [{"id": "mine", "num": 1, "owner": "anna", "name": "My exit"},
                               {"id": "foreign", "num": 2, "owner": "boris", "name": "Shared exit"},
                               {"id": "hidden", "num": 3, "name": "Private exit",
                                "pool_access": {"scope": "selected", "clients": ["another"]}},
                               {"id": "skipped", "num": 4, "name": "Excluded exit"}]
            st["routing"]["balance"] = {"skip": ["skipped"]}
        self.store.mutate(seed)
        traffic = {"month_rx": 30, "by_out": {"mine": [10, 5], "foreign": [20, 1],
                   "hidden": [1, 0], "skipped": [0, 3], "direct": [0, 4], "deleted": [5, 0]}}
        peers = [{"ip": "10.8.1.2", "public_key": "peer"}, {"ip": "10.8.1.3", "public_key": "another"}]
        with (mock.patch.object(state.engine, "clients", peers),
              mock.patch.object(state.engine, "recent_client_exits", {"peer": ["mine", "foreign", "hidden", "skipped"]}),
              mock.patch.object(state.engine, "default_out", return_value="up:foreign"),
              mock.patch.object(state.engine, "resolve_client", return_value=2),
              mock.patch.object(state.engine.traffic, "view", return_value=traffic)):
            st = self.store.snapshot()
            group, = state._client_rows(st, "anna")
        self.assertTrue(group["shared_exit"])
        self.assertEqual(group["shared_exit_name"], "Shared exit")
        self.assertTrue(group["shared_pool"])
        self.assertEqual(group["pool_traffic"], ["Shared exit"])
        self.assertEqual(group["active_exits"], [
            {"name": "My exit", "scope": "own"}, {"name": "Shared exit", "scope": "pool"},
        ])
        self.assertEqual(group["traffic"]["by_out"], {"mine": [10, 5]})
        self.assertEqual(group["traffic"]["month_rx"], 30)
        self.assertEqual(group["exit_traffic"], [
            {"name": "Shared exit", "scope": "pool", "month_rx": 20, "month_tx": 1},
            {"name": "My exit", "scope": "own", "month_rx": 10, "month_tx": 5},
            {"direct": True, "month_rx": 0, "month_tx": 4},
        ])
        self.assertNotIn("foreign", str(group))

    def test_group_clients_show_the_route_in_use_and_hide_exits_outside_the_pool(self):
        st = self.store.snapshot()
        st["client_owners"] = {"peer": "anna"}
        st["clients"] = {"peer": {"outbound": "up:mine"}}
        mine = {"id": "mine", "num": 1, "owner": "anna", "name": "Own exit", "fallback": "up:shared"}
        shared = {"id": "shared", "num": 2, "owner": "boris", "name": "Shared exit"}
        st["upstreams"] = [mine, shared]
        engine = Engine(self.store)
        engine.clients = [{"ip": "10.8.1.2", "public_key": "peer"}]
        engine.health = {"mine": {"healthy": False}, "shared": {"healthy": True}}

        def route():
            with mock.patch.object(state, "engine", engine):
                row, = state._client_rows(st, "anna")
            self.assertTrue(row["manual_route"])
            self.assertFalse(row["balanced"])
            self.assertFalse(row["shared_pool"])
            self.assertNotIn("up:shared", str(row))
            return row["effective"], row["shared_exit"], row["shared_exit_name"]

        self.assertEqual(route(), ("block", True, "Shared exit"))
        st["routing"]["balance"] = {"skip": ["shared"]}
        self.assertEqual(route(), ("block", True, None))
        shared["pool_access"] = {"scope": "owner", "clients": []}
        self.assertEqual(route(), ("block", False, None))
        mine["fallback"] = "direct"
        self.assertEqual(route(), ("direct", False, None))
        engine.health["mine"]["healthy"] = True
        self.assertEqual(route(), (1, False, None))

    def test_only_explicit_group_routes_are_enabled(self):
        expected = {
            "session": {"get_state", "logout", "change_password", "totp_setup", "totp_enable", "totp_disable",
                        "get_cps", "add_upstream",
                        "balance_history", "exit_history", "exit_availability", "exit_availability_details",
                        "exit_availability_preview", "group_telegram_link", "group_telegram_unlink",
                        "group_telegram_events"},
            "create-client": {"add_user"},
            "client": {"put_limits", "create_share", "renew_share", "delete_share", "put_client", "put_client_cps",
                       "put_client_host", "edit_user", "del_user", "user_config", "user_config_variant", "put_client_dns",
                       "client_speed_history"},
            "manage-exit": {"get_upstream_config", "edit_upstream"},
            "exit": {"get_exit_delete_info", "del_upstream", "edit_exit_sharing", "get_exit_sharing"},
        }
        actual = {}
        for handler, scope in auth.app.scopes.items():
            actual.setdefault(scope, set()).add(handler.__name__)
        self.assertEqual(actual, expected)
        for method, path, handler in auth.app.routes:
            if handler in auth.app.public or handler is auth.login or handler in auth.app.scopes:
                continue
            with self.subTest(method=method, path=path.pattern), self.assertRaises(HTTPError) as err:
                req = self.request(None)
                req.method = method
                auth.auth_mw(req)
            self.assertEqual(err.exception.code, 403)


class GroupTotpTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(os.path.join(directory, "state.json"))
        self.now = 2_000_000_000
        for name in ("_fails", "_inflight", "_group_code_fails", "_group_code_inflight", "_totp_pending", "_group_totp_pending"):
            self.enterContext(mock.patch.object(auth, name, {}))
        self.enterContext(mock.patch.object(auth, "store", self.store))
        self.enterContext(mock.patch.object(auth.time, "time", side_effect=lambda: self.now))
        self.enterContext(mock.patch.object(auth.time, "sleep"))
        self.enterContext(mock.patch.object(totp, "PATH", os.path.join(directory, "totp.json")))
        self.enterContext(mock.patch.object(totp, "_cache", (None, None)))
        self.enterContext(mock.patch.object(auth.notifier, "event"))
        for name in ("anna", "boris"):
            auth.create_account(name, name + "-test-password")
        self.enterContext(mock.patch.object(totp, "new_secret", side_effect=("A" * 32, "B" * 32, "C" * 32)))

    def request(self, handler, body=None, cookie=None, ip="192.0.2.10", params=None):
        req = SimpleNamespace(method="POST", headers={"Content-Type": "application/json"}, path="/api/test",
                              client_ip=ip, json=lambda **_: body or {}, cookies={auth.COOKIE: cookie},
                              scope=auth.app.scopes.get(handler), params=params or {}, account=None, authed=False)
        req.cookie = lambda _, value, **options: setattr(req, "session", value)
        if handler is not auth.login:
            auth.auth_mw(req)
        result = handler(req, **(params or {}))
        return result, getattr(req, "session", None)

    def login(self, name, code=None, ip="192.0.2.10"):
        return self.request(auth.login, {"username": name, "password": name + "-test-password", "code": code}, ip=ip)

    def enroll(self, name):
        _, old_cookie = self.login(name)
        setup, _ = self.request(auth.totp_setup, cookie=old_cookie)
        code = totp.code_at(setup["secret"], self.now // totp.STEP)
        _, cookie = self.request(auth.totp_enable, {"password": name + "-test-password", "code": code}, old_cookie)
        self.assertIsNone(auth.session_account(old_cookie))
        return setup["secret"], cookie

    def test_group_login_notifies_only_its_linked_chat_after_authentication(self):
        secret, _ = self.enroll("anna")
        cfg = notify.defaults() | {"enabled": True, "token": "12345:test", "chat_id": "900", "via": "auto"}

        def seed(st):
            st["settings"]["telegram"] = cfg
            st["telegram_groups"] = {
                name: {"link": {"chat": chat, "lang": "ru", "bot": "12345", "id": name,
                                "generation": st["panel_accounts"][name]["generation"]}}
                for name, chat in (("anna", "100"), ("boris", "200"))
            }

        self.store.mutate(seed)
        service = tggroups.GroupNotifications(self.store, SimpleNamespace(stop_ev=threading.Event()), None)
        self.enterContext(mock.patch.object(telegram, "group_notifications", service))
        sent = self.enterContext(mock.patch.object(notify, "send"))
        self.assertEqual(self.login("anna"), ({"ok": False, "need_code": True}, None))
        self.assertTrue(service.events.empty())
        with self.assertRaises(HTTPError):
            self.login("anna", "invalid")
        self.assertTrue(service.events.empty())

        self.now += totp.STEP
        code = totp.code_at(secret, self.now // totp.STEP)
        self.assertTrue(self.login("anna", code, "192.0.2.20")[0]["ok"])
        self.assertTrue(self.login("boris", ip="192.0.2.21")[0]["ok"])
        service.deliver(service.events.get_nowait())
        service.deliver(service.events.get_nowait())
        self.assertEqual(sent.call_args_list, [
            mock.call(cfg["token"], "100", "AWG Router\n🔑 Вход в панель с адреса 192.0.2.20.", "auto"),
            mock.call(cfg["token"], "200", "AWG Router\n🔑 Вход в панель с адреса 192.0.2.21.", "auto"),
        ])
        generation = self.store.peek(lambda st: st["panel_accounts"]["boris"]["generation"])
        tggroups.set_preferences(self.store, "boris", generation, {"login": False})
        self.assertTrue(self.login("boris")[0]["ok"])
        self.assertTrue(service.events.empty())
        tggroups.set_preferences(self.store, "boris", generation, {"login": True})
        self.assertTrue(self.login("boris")[0]["ok"])
        pending = service.events.get_nowait()
        self.store.mutate(lambda st: st["settings"]["telegram"]["group_events"].update(login=False))
        service.deliver(pending)
        self.assertEqual(sent.call_count, 2)
        self.assertTrue(self.login("boris")[0]["ok"])
        self.assertTrue(service.events.empty())
        self.assertTrue(tggroups.view(self.store.snapshot(), "boris", "test_bot")["events"]["login"]["locked"])

    def test_enrollment_isolated_between_groups_and_system_and_rejects_replay(self):
        sys_secret = totp.new_secret()
        totp.save({"secret": sys_secret, "since": self.now, "last_step": -1})
        first, old_session = self.enroll("anna")
        second, boris_session = self.enroll("boris")
        self.assertNotEqual(first, second)
        self.assertEqual(totp.load()["secret"], sys_secret)
        self.assertEqual(self.login("anna"), ({"ok": False, "need_code": True}, None))
        with mock.patch.object(backup, "store", self.store):
            self.assertNotIn("panel_accounts", backup.make_backup()["state"])

        with self.assertRaises(HTTPError) as err:
            self.login("anna", totp.code_at(first, self.now // totp.STEP))
        self.assertEqual(err.exception.code, 403)
        self.now += totp.STEP
        code = totp.code_at(first, self.now // totp.STEP)

        def sign_in(ip):
            try:
                return self.login("anna", code, ip)[0]["ok"]
            except HTTPError as error:
                return error.code

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertCountEqual(list(workers.map(sign_in, ("192.0.2.20", "192.0.2.21"))), [True, 403])
        self.now += totp.STEP
        _, new_session = self.request(auth.totp_disable, {"code": totp.code_at(first, self.now // totp.STEP)}, old_session)
        self.assertEqual(auth.session_account(new_session), "anna")
        self.assertIsNone(auth.session_account(old_session))
        self.assertEqual(auth.session_account(boris_session), "boris")
        self.assertTrue(self.login("anna")[0]["ok"])
        self.assertEqual(totp.load()["secret"], sys_secret)

    def test_group_can_neither_reset_factors_nor_lock_other_accounts(self):
        secret, group = self.enroll("anna")
        other_secret, _ = self.enroll("boris")
        for i in range(auth.CODE_MAX):
            with self.assertRaises(HTTPError) as err:
                self.login("anna", "invalid", f"198.51.100.{i}")
            self.assertEqual(err.exception.code, 403)
        self.now += totp.STEP
        with self.assertRaises(HTTPError) as err:
            self.login("anna", totp.code_at(secret, self.now // totp.STEP), "192.0.2.99")
        self.assertEqual(err.exception.code, 429)
        self.assertTrue(self.login("boris", totp.code_at(other_secret, self.now // totp.STEP))[0]["ok"])
        self.assertFalse(auth._code_locked())
        with self.assertRaises(HTTPError) as err:
            self.request(auth.edit_account, {"reset_totp": True}, group, params={"username": "boris"})
        self.assertEqual(err.exception.code, 403)
        self.request(auth.edit_account, {"reset_totp": True}, auth.make_session(), params={"username": "anna"})
        self.assertIsNone(auth.session_account(group))
        self.assertTrue(self.login("anna")[0]["ok"])
        self.assertTrue(self.login("boris")[0]["need_code"])

    def test_enrollment_needs_password_and_pending_setup_dies_on_reset(self):
        _, cookie = self.login("anna")
        setup, _ = self.request(auth.totp_setup, cookie=cookie)
        code = totp.code_at(setup["secret"], self.now // totp.STEP)
        with self.assertRaises(HTTPError) as err:
            self.request(auth.totp_enable, {"password": "wrong", "code": code}, cookie)
        self.assertEqual(err.exception.code, 403)
        self.request(auth.edit_account, {"reset_totp": True}, auth.make_session(), params={"username": "anna"})
        self.assertNotIn("anna", auth._group_totp_pending)
        _, new_cookie = self.login("anna")
        with self.assertRaises(HTTPError) as err:
            self.request(auth.totp_enable, {"password": "anna-test-password", "code": code}, new_cookie)
        self.assertEqual(err.exception.detail.key, "err.totp_expired")

    def test_system_can_save_password_access_and_factor_reset_together(self):
        _, old_session = self.enroll("anna")
        system = auth.make_session()
        data = {"enabled": False, "password": "new-anna-password", "reset_totp": True}
        self.request(auth.edit_account, data, system, params={"username": "anna"})
        self.assertIsNone(auth.session_account(old_session))
        self.assertEqual(self.store.peek(auth.account_summaries)[0],
                         {"username": "anna", "enabled": False, "totp": False, "last_login": self.now})
        self.request(auth.edit_account, {"enabled": True}, system, params={"username": "anna"})
        result, cookie = self.request(auth.login, {"username": "anna", "password": data["password"]})
        self.assertTrue(result["ok"])
        self.assertEqual(auth.session_account(cookie), "anna")

    def test_group_changes_own_password_and_keeps_second_factor(self):
        secret, session = self.enroll("anna")
        self.now += totp.STEP
        _, second_session = self.login("anna", totp.code_at(secret, self.now // totp.STEP))
        _, other_session = self.login("boris")
        system = auth.make_session()
        before = self.store.snapshot()["panel_accounts"]
        old = "anna-test-password"
        new = "new-anna-password"
        for current, password, code, key in (("incorrect", new, 403, "err.wrong_password"),
                                             (old, old, 400, "err.pw_same"),
                                             (old, "short", 400, "err.pw_length")):
            with self.subTest(key=key), self.assertRaises(HTTPError) as err:
                self.request(auth.change_password, {"current": current, "new": password}, session)
            self.assertEqual((err.exception.code, err.exception.detail.key), (code, key))
            self.assertEqual(self.store.snapshot()["panel_accounts"], before)

        result, renewed = self.request(auth.change_password, {"current": old, "new": new, "username": "boris"}, session)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(auth.session_account(renewed), "anna")
        self.assertIsNone(auth.session_account(session))
        self.assertIsNone(auth.session_account(second_session))
        self.assertEqual(auth.session_account(other_session), "boris")
        self.assertTrue(auth.check_session(system))
        saved = Store(self.store.path).snapshot()["panel_accounts"]
        self.assertEqual(saved["boris"], before["boris"])
        self.assertEqual(saved["anna"]["totp"], before["anna"]["totp"])
        with self.assertRaises(HTTPError) as err:
            self.login("anna")
        self.assertEqual(err.exception.detail.key, "err.wrong_password")
        self.assertEqual(self.request(auth.login, {"username": "anna", "password": new}),
                         ({"ok": False, "need_code": True}, None))
        self.now += totp.STEP
        result, cookie = self.request(auth.login, {"username": "anna", "password": new,
                                                   "code": totp.code_at(secret, self.now // totp.STEP)})
        self.assertTrue(result["ok"])
        self.assertEqual(auth.session_account(cookie), "anna")

    def test_group_password_change_cannot_overwrite_concurrent_reset(self):
        _, cookie = self.login("anna")
        original = auth._password_record
        reset = original("password-after-reset")

        def reset_while_hashing(password, **kwargs):
            self.store.mutate(lambda st: st["panel_accounts"]["anna"].update(reset, generation="f" * 32))
            return original(password, **kwargs)

        with mock.patch.object(auth, "_password_record", side_effect=reset_while_hashing):
            with self.assertRaises(HTTPError) as err:
                self.request(auth.change_password, {"current": "anna-test-password", "new": "new-anna-password"}, cookie)
        self.assertEqual(err.exception.code, 401)
        saved = self.store.snapshot()["panel_accounts"]["anna"]
        self.assertEqual(saved["hash"], reset["hash"])
        self.assertIsNone(auth.session_account(cookie))

    def test_last_login_is_persisted_after_successful_password_and_totp(self):
        self.assertNotIn("last_login", self.store.peek(auth.account_summaries)[0])
        secret, _ = self.enroll("anna")
        previous = self.now
        self.assertEqual(self.store.peek(auth.account_summaries)[0]["last_login"], previous)
        self.now += totp.STEP
        self.assertEqual(self.login("anna"), ({"ok": False, "need_code": True}, None))
        with self.assertRaises(HTTPError):
            self.login("anna", "invalid")
        self.assertEqual(self.store.peek(auth.account_summaries)[0]["last_login"], previous)
        _, cookie = self.login("anna", totp.code_at(secret, self.now // totp.STEP))
        self.assertEqual(auth.session_account(cookie), "anna")
        reloaded = Store(self.store.path)
        self.assertEqual(reloaded.peek(auth.account_summaries)[0]["last_login"], self.now)
        self.assertNotIn("last_login", reloaded.peek(auth.account_summaries)[1])


class GroupRoutingTest(unittest.TestCase):
    def test_revoked_shared_pin_follows_fallback_even_when_exit_is_still_public(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(directory, "state.json")))
        st = e.store.snapshot()
        u = {"id": "exit", "num": 1, "owner": "anna", "verified": True, "shared_groups": ["boris"]}
        st["upstreams"] = [u]
        st["client_owners"] = {"peer": "boris"}
        st["clients"]["peer"] = {**Store.pin_fields("exit", shared=True), "fixed_fallback": "block"}
        st["routing"].update(default="direct", rules=[])
        e.clients = [{"public_key": "peer", "ip": "10.8.1.2"}]
        e.health = {"exit": {"healthy": True}}
        e.rt = {"exit": object()}
        self.assertEqual(e.default_out(st, "peer"), "up:exit")

        u["shared_groups"].clear()
        self.assertEqual(e.resolve_client("up:exit", st, "peer"), 1)
        self.assertEqual(e.default_out(st, "peer"), "block")
        st["clients"]["peer"]["fixed_fallback"] = "auto"
        e._assign_groups(st)
        self.assertEqual(e.default_out(st, "peer"), "up:exit")
        self.assertEqual(e.group_balancer.decisions["peer"]["selection"], "pool_spare")

        u["pool_access"] = {"scope": "owner", "clients": []}
        e._assign_groups(st)
        self.assertEqual(e.default_out(st, "peer"), "block")
        u["shared_groups"].append("boris")
        self.assertEqual(e.default_out(st, "peer"), "up:exit")
        self.assertEqual(e.resolve_client("up:exit", st, "other"), "block")

    def test_group_balancing_indicator_matches_the_actual_policy_for_both_roles(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        e.target = e._fake
        e.clients = [{"ip": "10.8.1.2", "public_key": "system-peer", "enabled": True},
                     {"ip": "10.8.1.3", "public_key": "group-peer", "enabled": True}]
        st = e.store.snapshot()
        st["client_owners"] = {"group-peer": "anna"}
        st["routing"]["default"] = "up:reserve"
        st["upstreams"] = [{"id": "mine", "num": 1, "owner": "anna", "verified": True},
                           {"id": "reserve", "num": 2, "name": "Shared reserve"},
                           {"id": "private", "num": 3, "pool_access": {"scope": "owner", "clients": []}}]
        e.rt = {u["id"]: object() for u in st["upstreams"]}
        e.health = {uid: {"healthy": True} for uid in e.rt}
        with mock.patch.object(state, "engine", e):
            for failed, expected in ((None, "up:mine"), ("mine", "up:reserve"), ("reserve", "block")):
                if failed:
                    e.health[failed] = {"state": "down"}
                e._assign_groups(st)
                system, peer = state._client_rows(st, None)
                own, = state._client_rows(st, "anna")
                self.assertFalse(system["balanced"])
                self.assertEqual(peer["default"], expected)
                self.assertTrue(peer["balanced"])
                self.assertTrue(own["balanced"])
                self.assertEqual(own["shared_exit"], expected == "up:reserve")
                self.assertEqual(own["shared_exit_name"], "Shared reserve" if expected == "up:reserve" else None)
            st["clients"]["group-peer"] = {"fixed_exit": "mine"}
            e._assign_groups(st)
            own, = state._client_rows(st, "anna")
            self.assertFalse(own["balanced"])
            self.assertTrue(own["fixed_exit_assigned"])
            self.assertEqual(e.default_out(st, "group-peer"), "block")

            st["routing"]["balance"] = {"on": True}
            e.health["reserve"] = {"healthy": True}
            e.bal = {"system-peer": "reserve"}
            system, _ = state._client_rows(st, None)
            self.assertEqual(system["default"], st["routing"]["default"])
            self.assertTrue(system["balanced"])

    def test_live_sni_restarts_immediately_when_exit_access_changes(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        t = SimpleNamespace(key="demo", pid=4242)
        proc = mock.Mock()
        proc.poll.return_value = None
        e.sni = HelperRT(proc, f"demo|10.8.1.1|{sni.config.SNI_PROXY_PORT}", "old")
        e._sni_retry = time.time()
        st = e.store.snapshot()
        st["upstreams"] = [{"id": "private", "num": 1, "pool_access": {"scope": "selected", "clients": []}}]
        policy = {"rules": [], "default": "block", "domain": [(["sites"], "direct")]}
        with (mock.patch.object(sni.config, "DRY_RUN", False),
              mock.patch.multiple(sni, SNI_CONF=os.path.join(data, "sni.json"),
                                  SNI_BEAT=os.path.join(data, "sni.beat"), LOG_DIR=data),
              mock.patch.object(e, "_policies", return_value=(policy, {})),
              mock.patch.object(e, "_up_list", return_value=[]),
              mock.patch.object(e, "tunnel_addr", return_value=("10.8.1.1", "10.8.1.0/24")),
              mock.patch.object(e, "_sni_shared", return_value={}),
              mock.patch.object(e, "_stop_sni") as stop,
              mock.patch.object(e, "_input_rule"),
              mock.patch.object(sni.time, "sleep"),
              mock.patch.object(sni.subprocess, "Popen", return_value=proc) as start):
            self.assertEqual(e._sync_sni(t, st), sni.config.SNI_PROXY_PORT)
        stop.assert_called_once()
        start.assert_called_once()
        self.assertIn("|access=", e.sni.key)

    def test_private_exit_cannot_be_used_by_fallback_or_old_sticky_mark(self):
        r = RoutesMixin()
        r.bal_nums, r.rbal_nums = {1, 2}, {1, 3}
        r.over_quota = lambda _: False
        r.health = {"private": {"healthy": True}, "down": {"state": "down"}}
        st = {"upstreams": [{"id": "private", "num": 1, "pool_access": {"scope": "owner", "clients": ["invited"]}},
                            {"id": "down", "num": 2, "fallback": "up:private"}],
              "client_owners": {"guest": "anna", "invited": "anna"}}
        self.assertEqual(r.resolve_client("up:down", st, "guest"), "block")
        self.assertEqual(r.resolve_client("up:down", st, "invited"), 1)
        self.assertEqual(r.resolve_client("up:private", st, "system"), 1)
        self.assertEqual(r.resolve_client("up:private", st, None), "block")
        self.assertEqual(r.sticky_nums(st), {2, 3})

    def test_group_tcp_keeps_only_healthy_permitted_exits_and_respects_explicit_rules(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        ip = "10.8.1.2"
        e.clients = [{"ip": ip, "public_key": "peer"}]
        st = e.store.snapshot()
        st["client_owners"] = {"peer": "anna"}
        st["routing"]["rules"] = [{"lists": ["split"], "outbound": "up:home"}]
        home = {"id": "home", "num": 1, "owner": "anna", "verified": True}
        reserve = {"id": "reserve", "num": 2}
        st["upstreams"] = [home, reserve]
        e.rt = {u["id"]: object() for u in st["upstreams"]}
        e.health = {uid: {"healthy": True} for uid in e.rt}
        e.group_bal = {"peer": "home"}
        gp, cps = e._policies(st, labels=False)

        def rules():
            return nftgen.generate("awg0", {"split": ["203.0.113.0/24"]}, [{"num": 1}, {"num": 2}], gp, cps,
                                   group_tcp=e._group_tcp(st, cps))

        self.assertEqual(e._group_tcp(st, cps), {ip: (1, (1, 2))})
        text = rules()
        self.assertIn("ct mark { 0x80002001, 0x80002002 } meta mark set ct mark & 0x7fffffff", text)
        client_chain = text.split("chain p_1 {", 1)[1]
        self.assertIn("ip daddr @l_split goto o_u1\n\t\tmeta l4proto tcp ip saddr vmap @group_tcp", client_chain)
        st["routing"]["balance"] = {"skip": ["reserve"]}
        self.assertEqual(e._group_tcp(st, cps), {ip: (1, (1,))})
        st["routing"]["balance"]["skip"].clear()
        reserve["pool_access"] = {"scope": "selected", "clients": []}
        self.assertNotIn("0x80002002", rules())
        reserve["pool_access"]["clients"].append("peer")
        self.assertIn("0x80002002", rules())
        e.health["reserve"]["group_quality"] = "unreachable"
        self.assertNotIn("0x80002002", rules())
        st["clients"]["peer"] = {"fixed_exit": "home"}
        gp, cps = e._policies(st, labels=False)
        self.assertNotIn("@group_tcp", rules())

    def test_pin_bypasses_balanced_rules_but_never_falls_back(self):
        r = RoutesMixin()
        r.health = {"mine": {"healthy": True}}
        r.over_quota = lambda _: False
        r.rt = {"mine": object()}
        st = {"client_owners": {"peer": "anna"}, "clients": {"peer": {"fixed_exit": "mine"}},
              "upstreams": [{"id": "mine", "num": 1, "owner": "anna", "fallback": "direct"}],
              "routing": {"default": "direct", "balance": {"on": True, "skip": ["mine"]},
                          "rules": [{"lists": ["some"], "balance": ["else"]}]}}
        pol = r.policy_for(st, "peer")
        self.assertEqual(pol["rules"], [])
        self.assertFalse(pol["balanced"])
        self.assertIsNone(pol["group"])
        self.assertEqual(r.default_out(st, "peer", pol), "up:mine")
        r.health["mine"] = {"healthy": True, "group_quality": "unreachable"}
        self.assertEqual(r.default_out(st, "peer", pol), "block")
        r.health["mine"] = {"state": "down"}
        self.assertEqual(r.default_out(st, "peer", pol), "block")
        st["upstreams"].clear()
        self.assertEqual(r.default_out(st, "peer", pol), "block")

    def test_auto_pin_fails_over_with_pool_access_and_returns_on_recovery(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        ip = "10.8.1.2"
        e.clients = [{"public_key": "peer", "ip": ip}]
        st = e.store.snapshot()
        st["client_owners"] = {"peer": "anna"}
        st["clients"] = {"peer": {"fixed_exit": "mine", "fixed_fallback": "auto"}}
        st["routing"]["rules"] = [{"lists": ["some"], "outbound": "direct"}]
        st["upstreams"] = [
            {"id": "mine", "num": 1, "owner": "anna", "verified": True, "fallback": "direct"},
            {"id": "private", "num": 2, "owner": "boris", "verified": True,
             "pool_access": {"scope": "owner", "clients": []}},
            {"id": "shared", "num": 3},
        ]
        e.rt = {u["id"]: object() for u in st["upstreams"]}
        e.health = {uid: {"healthy": True} for uid in e.rt}

        def verify(out, policy_out, pools):
            e._assign_groups(st)
            self.assertEqual(e.default_out(st, "peer"), out)
            _, policies = e._policies(st, labels=False)
            self.assertEqual((policies[ip]["default"], policies[ip]["rules"]), (policy_out, []))
            self.assertEqual(e._group_tcp(st, policies), pools)

        verify("up:mine", 1, {})
        e.health["mine"] = {"healthy": False}
        verify("up:shared", 3, {ip: (3, (3,))})
        st["routing"]["balance"] = {"skip": ["shared"]}
        verify("block", "block", {})
        e.health["mine"] = {"healthy": True}
        verify("up:mine", 1, {})

    def test_verified_own_exit_then_shared_exit_and_never_direct(self):
        routes = RoutesMixin()
        routes.balancer = balance.Balancer()
        routes.group_balancer = balance.GroupBalancer()
        routes.traffic = SimpleNamespace(out_used=lambda _: 0)
        routes.over_quota = lambda _: False
        routes.rt = {"mine": object(), "shared": object()}
        routes.health = {"mine": {"healthy": True}, "shared": {"healthy": True}}
        routes.clients = [{"public_key": "peer", "ip": "10.8.1.2"}]
        exits = [{"id": "mine", "num": 1, "owner": "anna", "verified": True},
                 {"id": "shared", "num": 2, "owner": "boris", "verified": True}]
        st = {"client_owners": {"peer": "anna"}, "clients": {}, "upstreams": exits,
              "routing": {"default": "direct", "rules": []}}
        for failed, want in ((None, "up:mine"), ("mine", "up:shared"), ("shared", "block")):
            if failed:
                routes.health[failed] = {"healthy": False, "state": "down"}
            routes._assign_groups(st)
            self.assertEqual(routes.default_out(st, "peer"), want)
            self.assertTrue(Store.can_add_client(st, "anna"))  # временный отказ не отменяет первичную проверку
        self.assertEqual(routes.default_out(st, "legacy-peer"), "direct")


class ManualExitMoveTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.engine = Engine(Store(os.path.join(directory, "state.json")))
        self.store = self.engine.store
        self.pk = "A" * 43 + "="
        self.engine.clients = [{"public_key": self.pk, "ip": "10.8.1.2", "enabled": True}]
        self.enterContext(mock.patch.object(routing, "engine", self.engine))
        self.enterContext(mock.patch.object(routing, "store", self.store))

        def seed(st):
            st["routing"]["balance"] = {"on": True, "skip": ["skipped"]}
            st["clients"][self.pk] = {"outbound": "inherit", "note": "keep this"}
            st["upstreams"] = [
                dict(id="home", num=1, name="Home", owner="anna", verified=True),
                dict(id="reserve", num=2, name="Reserve"),
                dict(id="private", num=3, name="Private", owner="boris", verified=True,
                     pool_access={"scope": "owner", "clients": []}),
                dict(id="skipped", num=4, name="Skipped"),
                dict(id="disabled", num=5, name="Disabled", enabled=False),
                dict(id="new", num=6, name="Unverified", owner="anna"),
            ]
        self.store.mutate(seed)
        self.engine.rt = {u["id"]: object() for u in self.store.snapshot()["upstreams"]}
        self.engine.health = {uid: {"healthy": True} for uid in self.engine.rt}

    def move(self, uid):
        return routing.move_client_exit(SimpleNamespace(json=lambda: {"exit": uid}), self.pk)

    def apply_routes(self, status="applied"):
        st = self.store.snapshot()
        self.engine._balance(st)
        self.engine._prepare_group_balance(st)
        self.engine._finish_group_balance(status)
        return self.engine.default_out(st, self.pk)

    def test_group_manual_move_reports_apply_and_retries_without_changing_client_settings(self):
        self.store.mutate(lambda st: st.update(client_owners={self.pk: "anna"}))
        self.assertEqual(self.apply_routes(), "up:home")
        self.engine.health["reserve"]["group_quality"] = "slow"
        before = self.store.snapshot()
        options = routing.client_exit_move_options(None, self.pk)
        self.assertEqual(options["current"]["id"], "home")
        self.assertEqual([u["id"] for u in options["exits"]], ["home", "reserve"])
        self.assertEqual(self.move("home"), {"queued": False})
        self.assertEqual(self.move("reserve"), {"queued": True})
        self.assertTrue(self.engine.wake.is_set())
        self.apply_routes("failed")
        options = routing.client_exit_move_options(None, self.pk)
        self.assertEqual((options["current"]["id"], options["pending"]), ("home", "reserve"))
        self.assertEqual(self.apply_routes(), "up:reserve")
        self.assertEqual(self.apply_routes(), "up:reserve")
        self.assertEqual(self.store.snapshot(), before)
        journal = self.engine.balance_journal.recent_for("anna")
        self.assertEqual([(r["reason"], r["status"]) for r in journal[:2]],
                         [("manual_move", "applied"), ("manual_move", "failed")])
        self.engine.health["reserve"].update(healthy=False, group_quality="unreachable")
        self.assertEqual(self.apply_routes(), "up:home")

    def test_system_balancing_uses_manual_exit_then_resumes_automatically(self):
        self.engine.balancer.assign[self.pk] = "home"
        self.assertEqual(self.apply_routes(), "up:home")
        self.engine.health["reserve"]["group_quality"] = "slow"
        self.assertEqual(self.move("reserve"), {"queued": True})
        self.assertEqual(self.apply_routes(), "up:reserve")
        self.assertEqual(self.apply_routes(), "up:reserve")
        row, = self.engine.balance_journal.summary(None)["recent"]
        self.assertEqual((row["scope"], row["reason"], row["from"], row["to"]),
                         ("default", "manual_move", "home", "reserve"))
        self.engine.balancer.moved[self.pk] -= balance.CLIENT_PAUSE
        self.assertEqual(self.apply_routes(), "up:home")

    def test_declines_ineligible_exits_and_rechecks_after_queuing(self):
        for uid in ("private", "skipped", "disabled", "new", "missing", ["reserve"]):
            with self.subTest(uid=uid), self.assertRaises(HTTPError) as err:
                self.move(uid)
            self.assertEqual((err.exception.code, err.exception.detail.key), (409, "err.client_exit_unavailable"))
        self.assertFalse(self.engine.wake.is_set())
        self.engine.balancer.assign[self.pk] = "home"
        self.apply_routes()
        self.move("reserve")
        self.engine.health["reserve"]["healthy"] = False
        self.assertEqual(self.apply_routes(), "up:home")
        self.assertIsNone(routing.client_exit_move_options(None, self.pk)["pending"])
        self.assertFalse(self.engine.balance_journal.summary(None)["recent"])

    def test_disabled_manual_and_pinned_clients_are_rejected(self):
        self.engine.clients[0]["enabled"] = False
        with self.assertRaises(HTTPError) as err:
            self.move("reserve")
        self.assertEqual(err.exception.detail.key, "err.client_exit_not_auto")
        self.engine.clients[0]["enabled"] = True
        for policy in ({"outbound": "direct"}, {"fixed_exit": "home", "fixed_fallback": "auto"}):
            self.store.mutate(lambda st: st["clients"].update({self.pk: policy}))
            with self.assertRaises(HTTPError) as err:
                self.move("reserve")
            self.assertEqual(err.exception.detail.key, "err.client_exit_not_auto")


class SharedPoolTest(unittest.TestCase):
    @staticmethod
    def member(uid, owner, quality="stable", quota=0):
        return {"id": uid, "owner": owner, "up": 100, "down": 100, "quality": quality, "quota_used": quota}

    def test_shared_exit_moves_the_client_that_relieves_the_congested_direction(self):
        source = {**self.member("home", "anna"), "shared_groups": {"boris"}}
        reserve = self.member("reserve", None)
        group, stats = balance.GroupBalancer(), balance.Balancer()
        owners = {"owner": "anna", "recipient": "boris"}
        group.assign = dict.fromkeys(owners, "home")
        stats.exit_rate = {"home": [6_000_000, 11_750_000]}
        stats.client_rate = {("owner", "home"): [6_000_000, 2_000_000],
                             ("recipient", "home"): [0, 4_000_000]}
        group.plan([source, reserve], owners, stats, .85, 0)
        self.assertEqual(group.plan([source, reserve], owners, stats, .85, balance.SUSTAIN),
                         {"owner": "home", "recipient": "reserve"})

    def test_granted_exit_is_preferred_over_pool_but_not_over_own_exit(self):
        group, stats = balance.GroupBalancer(), balance.Balancer()
        own = self.member("own", "boris")
        granted = {**self.member("granted", "anna"), "shared_groups": {"boris"}}
        public = self.member("public", None)
        owners = {"peer": "boris"}
        self.assertEqual(group.plan([public, granted, own], owners, stats, .85, 0), {"peer": "own"})
        self.assertEqual(group.plan([public, granted], owners, stats, .85, 1), {"peer": "granted"})
        self.assertEqual(group.plan([public], owners, stats, .85, 2), {"peer": "public"})
        self.assertEqual(group.plan([public, granted], owners, stats, .85, 3), {"peer": "granted"})

    def test_congested_exit_moves_pool_first_then_owner_and_grantees_on_equal_terms(self):
        source = {**self.member("home", "anna"), "shared_groups": {"boris"}}
        target = self.member("reserve", None)
        for expected, client_rates in (("visitor", (3_500_000, 3_000_000, 2_500_000)),
                                       ("owner", (4_000_000, 3_000_000, 0)),
                                       ("recipient", (3_000_000, 4_000_000, 0))):
            with self.subTest(expected=expected):
                group, stats = balance.GroupBalancer(), balance.Balancer()
                owners = {"owner": "anna", "recipient": "boris", "visitor": "vera"}
                group.assign = dict.fromkeys(owners, "home")
                stats.exit_rate = {"home": [0, 11_750_000]}
                stats.client_rate = {(client, "home"): [0, rate] for client, rate in zip(owners, client_rates)}
                group.plan([source, target], owners, stats, .85, 0)
                selected = group.plan([source, target], owners, stats, .85, balance.SUSTAIN)
                self.assertEqual([pk for pk, uid in selected.items() if uid == "reserve"], [expected])

    def test_access_limits_initial_assignment_and_invalidates_old_assignment(self):
        private = {**self.member("private", None), "allowed_clients": {"allowed"}}
        slow = self.member("slow", "anna", quality="slow")
        group, normal = balance.GroupBalancer(), balance.Balancer()
        group.assign = {"banned": "private"}
        normal.assign = {"banned": "private"}
        self.assertEqual(group.plan([private, slow], {"allowed": "anna", "banned": "anna"}, normal, .85, 0),
                         {"allowed": "private", "banned": "slow"})
        self.assertEqual(normal.plan([private, slow], ["banned"], 0), {"banned": "slow"})
        self.assertEqual(normal.plan([private], ["banned"], 10), {})
        self.assertEqual(group.plan([private], {"banned": "anna"}, normal, .85, 10), {})

    def test_both_local_exits_then_stable_reserve_without_hard_quota(self):
        pool, stats = balance.GroupBalancer(), balance.Balancer()
        exits = [self.member("a", "anna"), self.member("b", "anna"), self.member("c", "boris", quota=1)]
        owners = {pk: "anna" for pk in "1234"}
        first = pool.plan(exits, owners, stats, .85, 0)
        self.assertEqual(sorted(first.values()), ["a", "a", "b", "b"])
        exits[0]["quality"] = "slow"
        self.assertEqual(set(pool.plan(exits, owners, stats, .85, 10).values()), {"b"})
        exits[1]["quality"] = "slow"
        self.assertEqual(set(pool.plan(exits, owners, stats, .85, 20).values()), {"c"})
        exits[0]["quality"] = "stable"
        self.assertIn("a", pool.plan(exits, owners, stats, .85, 30).values())

    def test_solo_active_client_hitting_capacity_stays_on_its_exit(self):
        pool, stats = balance.GroupBalancer(), balance.Balancer()
        home, reserve = self.member("home", "anna"), self.member("reserve", "boris")
        owners = {"active": "anna", "idle": "anna"}
        pool.assign = {"active": "home", "idle": "home"}
        stats.exit_rate = {"home": [0, 12_500_000]}
        stats.client_rate = {("active", "home"): [0, 12_500_000]}
        for now in (0, balance.SUSTAIN, balance.SUSTAIN + balance.STEP):
            self.assertEqual(pool.plan([home, reserve], owners, stats, .85, now)["active"], "home")
            self.assertNotIn("active", pool.decisions)
        home["quality"] = "slow"
        self.assertEqual(pool.plan([home, reserve], owners, stats, .85, 400)["active"], "home")
        fresh = balance.GroupBalancer()
        self.assertEqual(fresh.plan([home, reserve], {"active": "anna"}, stats, .85, 0), {"active": "home"})
        self.assertEqual(pool.plan([reserve], owners, stats, .85, 500)["active"], "reserve")
        self.assertEqual(pool.decisions["active"]["reason"], "unavailable")

    def test_overload_move_requires_material_improvement_and_keeps_cooldown(self):
        pool, stats = balance.GroupBalancer(), balance.Balancer()
        home, reserve = self.member("home", "anna"), self.member("reserve", "boris")
        owners = {"a": "anna", "b": "anna"}
        pool.assign = {"a": "home", "b": "home"}
        stats.exit_rate = {"home": [0, 12_000_000], "reserve": [0, 9_000_000]}
        stats.client_rate = {("a", "home"): [0, 1_500_000], ("b", "home"): [0, 10_500_000]}
        for now in (0, balance.SUSTAIN, balance.SUSTAIN + 10):
            self.assertEqual(pool.plan([home, reserve], owners, stats, .85, now), {"a": "home", "b": "home"})
        stats.exit_rate["reserve"] = [0, 2_500_000]
        stats.client_rate = {("a", "home"): [0, 4_000_000], ("b", "home"): [0, 8_000_000]}
        moved = pool.plan([home, reserve], owners, stats, .85, 150)
        self.assertEqual(sorted(moved.values()), ["home", "reserve"])
        decision, = pool.decisions.values()
        self.assertEqual(decision["reason"], "sustained_load")
        self.assertEqual(decision["active_on_source"], 2)
        self.assertEqual(pool.plan([home, reserve], owners, stats, .85, 151), moved)

    def test_spills_new_clients_and_moves_borrowed_traffic_first_after_sustained_load(self):
        pool, stats = balance.GroupBalancer(), balance.Balancer()
        exits = [self.member("a", "anna"), self.member("b", "boris"), self.member("c", "clara")]
        pool.assign = {"owned": "a", "borrowed": "a"}
        owners = {"owned": "anna", "borrowed": "boris", "new": "anna"}
        stats.exit_rate = {"a": [0, 11_750_000], "b": [0, 12_000_000]}
        stats.client_rate = {("owned", "a"): [0, 3_000_000], ("borrowed", "a"): [0, 2_000_000]}
        self.assertEqual(pool.plan(exits, owners, stats, .85, 0), {"owned": "a", "borrowed": "a", "new": "c"})
        self.assertEqual(pool.plan(exits, owners, stats, .85, balance.SUSTAIN - 1)["borrowed"], "a")
        moved = pool.plan(exits, owners, stats, .85, balance.SUSTAIN)
        self.assertEqual(moved, {"owned": "a", "borrowed": "c", "new": "c"})
        self.assertEqual(pool.plan(exits, owners, stats, .85, balance.SUSTAIN + 1), moved)

    def test_quality_requires_repeated_degradation_and_recovery(self):
        quality = balance.group_quality
        self.assertEqual(quality((35,), "checking", 500, 2), "stable")
        self.assertEqual(quality((35, None), "stable", 500, 2), "stable")
        self.assertEqual(quality((800, None), "stable", 500, 2), "slow")
        self.assertEqual(quality((None, None), "slow", 500, 2), "unreachable")
        self.assertEqual(quality((None, 35), "unreachable", 500, 2), "unreachable")
        self.assertEqual(quality((35, 140), "unreachable", 500, 2), "stable")
        good = {"latency_ms": 42, "tls": [2, 2], "udp_loss_pct": 0, "endpoint_loss_pct": 50}
        udp_misses = {**good, "udp_loss_pct": 100, "udp": [[0, 3], [0, 3]]}
        lossy = {**good, "tls": [1, 2], "udp_loss_pct": 33, "endpoint_loss_pct": None}
        self.assertEqual(quality((good, good), "checking", 500, 2), "stable")
        self.assertEqual(quality((udp_misses, udp_misses), "checking", 500, 2), "stable")
        self.assertEqual(quality((good, lossy), "stable", 500, 2), "stable")
        self.assertEqual(quality((lossy, lossy), "stable", 500, 2), "lossy")
        self.assertEqual(quality((lossy, good), "lossy", 500, 2), "lossy")
        self.assertEqual(quality((good, good), "lossy", 500, 2), "stable")
        impaired = {**good, "tls": [1, 2]}
        self.assertEqual(quality((impaired, impaired), "stable", 500, 2), "lossy")
        self.assertEqual(quality((lossy, lossy), "stable", 500, 2, loss=35), "stable")
        udp_only = {"latency_ms": None, "tls": [0, 2], "udp": [[3, 3], [0, 3]]}
        self.assertEqual(quality((udp_only, udp_only), "checking", 500, 2), "lossy")
        silent = {**udp_only, "udp": [[0, 3], [0, 3]]}
        self.assertEqual(quality((silent, silent), "lossy", 500, 2), "unreachable")

    def test_probe_is_restricted_to_the_exit_interface_and_mark(self):
        r = UpRT(3, "config", "target")
        r.group_icmp_due = 0
        target = mock.Mock()
        result = {"latency_ms": 123, "tls": [2, 2], "udp": [[2, 3], [0, 3]], "endpoint": [0, 4]}
        target.ns.return_value = SimpleNamespace(returncode=0, stdout=json.dumps(result))
        TunnelsMixin._probe_group_exit(target, r, "192.0.2.2", True)
        self.assertEqual(target.ns.call_args.args[0][3:],
                         [str(nftgen.mark_for(3)), "--health", r.iface, "--endpoint=192.0.2.2", "--udp"])
        sample, = r.group_probes
        self.assertEqual(sample["latency_ms"], 123)
        self.assertEqual(sample["udp_loss_pct"], 33)
        self.assertIsNone(sample["endpoint_loss_pct"])
        target.ns.return_value = SimpleNamespace(returncode=0, stdout=json.dumps({
            **result, "udp": [[0, 3], [0, 3]], "endpoint": [3, 4]}))
        first_icmp = r.group_icmp_probes[-1]
        next_round = r.group_icmp_due
        with mock.patch("app.engine.tunnels.time.monotonic", return_value=next_round - 1):
            TunnelsMixin._probe_group_exit(target, r, "192.0.2.2", True)
        self.assertEqual(target.ns.call_args.args[0][3:], [str(nftgen.mark_for(3)), "--health", r.iface, "--udp"])
        self.assertEqual(r.group_probes[-1]["udp_loss_pct"], 100)
        self.assertIsNone(r.group_probes[-1]["endpoint"])
        self.assertEqual(r.group_icmp_probes, (first_icmp,))

        with mock.patch("app.engine.tunnels.time.monotonic", return_value=next_round):
            TunnelsMixin._probe_group_exit(target, r, "192.0.2.2", True)
        self.assertIn("--endpoint=192.0.2.2", target.ns.call_args.args[0])
        self.assertEqual(r.group_probes[-1]["endpoint_loss_pct"], 25)

    def test_icmp_waits_at_least_an_hour_and_reschedules_each_exit_independently(self):
        first = UpRT(3, "config", "target")
        second = UpRT(4, "config", "target")
        target = mock.Mock()
        target.ns.return_value = SimpleNamespace(returncode=0, stdout=json.dumps({
            "latency_ms": 42, "tls": [2, 2], "udp": [[3, 3], [3, 3]], "endpoint": [4, 4],
        }))
        start = 100
        later = 70 * 60
        with (
            mock.patch("app.engine.tunnels.time.monotonic") as clock,
            mock.patch("app.engine.tunnels.random.uniform",
                       side_effect=[GROUP_ICMP_MIN_INTERVAL, GROUP_ICMP_MAX_INTERVAL, later, GROUP_ICMP_MIN_INTERVAL])
            as jitter,
        ):
            def measure(exit_rt, elapsed):
                clock.return_value = start + elapsed
                TunnelsMixin._probe_group_exit(target, exit_rt, f"192.0.2.{exit_rt.num}", True)
                args = target.ns.call_args.args[0]
                self.assertIn("--udp", args)
                self.assertEqual(exit_rt.group_probes[-1]["tls"], [2, 2])
                return any(arg.startswith("--endpoint=") for arg in args)

            self.assertFalse(measure(first, 0))
            self.assertFalse(measure(second, 0))
            self.assertEqual(first.group_icmp_due, start + GROUP_ICMP_MIN_INTERVAL)
            self.assertEqual(second.group_icmp_due, start + GROUP_ICMP_MAX_INTERVAL)
            self.assertFalse(measure(first, GROUP_ICMP_MIN_INTERVAL - 1))
            self.assertTrue(measure(first, GROUP_ICMP_MIN_INTERVAL))
            self.assertFalse(measure(second, GROUP_ICMP_MAX_INTERVAL - 1))
            self.assertTrue(measure(second, GROUP_ICMP_MAX_INTERVAL))
            self.assertEqual(first.group_icmp_due, start + GROUP_ICMP_MIN_INTERVAL + later)
            self.assertEqual(second.group_icmp_due, start + GROUP_ICMP_MAX_INTERVAL + GROUP_ICMP_MIN_INTERVAL)
            self.assertFalse(measure(first, GROUP_ICMP_MIN_INTERVAL * 2))
            self.assertEqual(jitter.call_args_list, [mock.call(GROUP_ICMP_MIN_INTERVAL, GROUP_ICMP_MAX_INTERVAL)] * 4)

    def test_probe_rejects_invalid_counts_and_resets_the_baseline_on_owner_or_endpoint_change(self):
        r = UpRT(3, "config", "target")
        r.group_icmp_due = 0
        target = mock.Mock()
        good = {"latency_ms": 21, "tls": [2, 2], "udp": [[3, 3], [3, 3]], "endpoint": [4, 4]}

        def measure(result, endpoint, owner):
            target.ns.return_value = SimpleNamespace(returncode=0, stdout=json.dumps(result))
            with mock.patch("app.engine.tunnels.time.monotonic", return_value=r.group_icmp_due):
                TunnelsMixin._probe_group_exit(target, r, endpoint, True, owner)

        silent = {**good, "udp": [[0, 3], [0, 3]], "endpoint": [0, 4]}
        measure(good, "192.0.2.1", "anna")
        previous = r.group_probes
        for invalid in ({"endpoint": [0, 0]}, {"tls": [3, 2]}, {"udp": [[4, 4], None]}):
            measure({**good, **invalid}, "192.0.2.2", "boris")
            self.assertIs(r.group_probes, previous)
        measure(silent, "192.0.2.1", "boris")
        sample, = r.group_probes
        self.assertIsNone(sample["udp_loss_pct"])
        self.assertIsNone(sample["endpoint_loss_pct"])
        self.assertEqual(len(r.group_icmp_probes), 1)
        measure(good, "192.0.2.1", "boris")
        measure(silent, "192.0.2.2", "boris")
        sample, = r.group_probes
        self.assertIsNone(sample["udp_loss_pct"])
        self.assertIsNone(sample["endpoint_loss_pct"])

    def test_quality_moves_clients_only_to_permitted_working_exits(self):
        group, global_balancer = balance.GroupBalancer(), balance.Balancer()
        home = self.member("home", "anna")
        reserve = {**self.member("reserve", "boris"), "allowed_clients": {"mobile"}}
        owners = {"mobile": "anna", "private": "anna"}
        for quality, expected in (("stable", "home"), ("lossy", "reserve")):
            members = [{**home, "quality": quality}, reserve]
            grouped = group.plan(members, owners, global_balancer, .85, 100)
            self.assertEqual(grouped, {"mobile": expected, "private": "home"})
            self.assertEqual(global_balancer.plan(members, list(owners), 100), grouped)
        self.assertEqual(group.decisions["mobile"]["reason"], "packet_loss")

    def test_a_slow_but_working_exit_is_preferred_over_a_lossy_exit(self):
        group = balance.GroupBalancer()
        home, reserve = self.member("home", "anna", "lossy"), self.member("reserve", "boris", "slow")
        for hold, expected in ((True, "home"), (False, "reserve")):
            group.assign = {"client": "home"}
            self.assertEqual(group.plan([home, reserve], {"client": "anna"}, balance.Balancer(), .85, 1000, hold=hold),
                             {"client": expected})

    def test_fixed_exit_degradation_respects_fallback_policy_and_node_guard(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        st = e.store.snapshot()
        st["client_owners"] = {"client": "anna"}
        st["clients"] = {"client": {"fixed_exit": "home", "fixed_fallback": "block"}}
        st["upstreams"] = [{"id": uid, "name": uid, "num": num} for uid, num in (("home", 3), ("reserve", 4))]
        for u in st["upstreams"]:
            e.rt[u["id"]] = UpRT(u["num"], "config", "target")
        e.health = {"home": {"healthy": True, "group_quality": "lossy"},
                    "reserve": {"healthy": True, "group_quality": "stable"}}
        e.group_bal = {"client": "reserve"}
        self.assertEqual(e.default_out(st, "client"), "up:home")
        st["clients"]["client"]["fixed_fallback"] = "auto"
        self.assertEqual(e.default_out(st, "client"), "up:reserve")
        e.node_health = {"hold": True}
        self.assertEqual(e.default_out(st, "client"), "up:home")
        e.health["home"].update(healthy=False, state="down")
        self.assertEqual(e.default_out(st, "client"), "up:reserve")
        st["upstreams"][1].update(owner="boris", verified=True, pool_access={"scope": "owner", "clients": []})
        self.assertEqual(e.default_out(st, "client"), "block")

    def test_node_guard_setting_pauses_only_for_confirmed_conditions(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        st = e.store.snapshot()
        target = SimpleNamespace(key="test")
        e.node_monitor.update = mock.Mock(side_effect=lambda *a, **kw: {"hold": True, "status": "shared"})
        e._srv_up = True
        e._update_node_health(target, st)
        self.assertTrue(e.node_health["hold"])
        st["routing"]["balance"] = {"node_guard": False}
        with mock.patch("app.engine.time.time", return_value=1234):
            e._update_node_health(target, st)
        self.assertFalse(e.node_health["hold"])
        self.assertEqual(e.node_health["status"], "shared")
        self.assertEqual(e._exit_quality_since, 1234)
        e._srv_up = False
        e._update_node_health(target, st)
        self.assertTrue(e.node_health["hold"])
        self.assertEqual(e.node_monitor.update.call_count, 3)

    def test_journal_records_retried_apply_once_and_explains_tls_failure(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        st = e.store.snapshot()
        st["upstreams"] = [{"id": uid, "name": uid} for uid in ("home", "reserve")]
        e.clients = [{"public_key": "client", "name": "Client"}]
        e.group_balance_owners = {"client": "anna"}
        e._group_applied = {"client": "home"}
        e.group_bal = {"client": "reserve"}
        e.group_balancer.decisions = {"client": {"from": "home", "to": "reserve", "reason": "packet_loss"}}
        e.health = {"home": {"path_probe": {"tls": [0, 2], "udp": [[3, 3], [3, 3]]}}}
        for _ in range(2):
            with self.assertRaises(OSError), e._group_apply_attempt():
                e._prepare_group_balance(st)
                raise OSError("nft apply")
        e._prepare_group_balance(st)
        e._finish_group_balance("applied")
        self.assertEqual(e._group_applied, {"client": "reserve"})
        rows = e.balance_journal.history(time.time(), 7, 0, 10, lambda row: row)
        self.assertEqual([(row["status"], row["reason"]) for row in rows],
                         [("applied", "probe_unreachable"), ("failed", "probe_unreachable")])
        self.assertTrue(all(row["source_loss_pct"] is None for row in rows))

    def test_awg_internet_failure_respects_private_exits_node_hold_and_config_changes(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        st = e.store.snapshot()
        st["upstreams"] = [{"id": "exit", "name": "Exit", "num": 3, "owner": "anna",
                            "verified": True, "fallback": "block"}]
        e.health = {"exit": {"healthy": True, "handshake_healthy": True, "state": "up",
                             "endpoint": "192.0.2.2:51820"}}
        r = e.rt["exit"] = UpRT(3, "original", "target")
        now = time.time()
        good = {"at": now - 60, "_owner": "anna", "_endpoint": "192.0.2.2", "tls": [2, 2], "latency_ms": 35}
        failures = tuple({**good, "at": now - delay, "tls": [0, 2], "latency_ms": None} for delay in (45, 25, 5))

        event = self.enterContext(mock.patch.object(e, "event"))

        def notices():
            return [call.args[1].key for call in event.call_args_list if call.args[1].key.startswith("ev.upstream_")]

        with mock.patch("app.engine.tunnels.config.DRY_RUN", False), mock.patch("app.engine.tunnels.config.DATA_DIR", data):
            r.group_probes = failures
            e._update_group_health(None, st)
            self.assertEqual(e.resolve("up:exit", st), 3)
            self.assertTrue(e._group_exit_available(st, st["upstreams"][0], ()))
            r.group_probes = (good,)
            e._update_group_health(None, st)
            e._internet_seen = None    # следующая проверка читает сохранённое знание после перезапуска
            e.node_health = {"hold": True}
            r.group_probes = failures
            e._update_group_health(None, st)
            self.assertEqual(e.resolve("up:exit", st), 3)
            e.node_health = {"hold": False}
            e._exit_quality_since = failures[0]["at"]
            e._update_group_health(None, st)
            self.assertEqual(e.resolve("up:exit", st), "block")
            self.assertTrue(e.health["exit"]["handshake_healthy"])
            self.assertFalse(e._group_exit_available(st, st["upstreams"][0], ()))
            self.assertEqual(notices(), ["ev.upstream_failed"])
            for up in (False, True):
                e.health["exit"].update(state="up" if up else "stale", handshake_healthy=up, healthy=up)
                e._update_group_health(None, st)
            self.assertEqual(notices(), ["ev.upstream_failed"])
            r.group_probes = (*failures[1:], {**good, "at": now})
            e._update_group_health(None, st)
            self.assertEqual(e.resolve("up:exit", st), 3)
            self.assertEqual(notices(), ["ev.upstream_failed", "ev.upstream_ok"])
            r = e.rt["exit"] = UpRT(3, "new-config", "target")
            r.group_probes = failures
            e._update_group_health(None, st)
            self.assertEqual(e.resolve("up:exit", st), 3)

    def test_quality_after_node_recovery_only_uses_new_samples(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        st = e.store.snapshot()
        u = {"id": "exit", "name": "Exit", "num": 3, "owner": "anna", "verified": True}
        st["upstreams"] = [u]
        e.health = {"exit": {"healthy": True, "state": "up", "endpoint": "192.0.2.2:51820"}}
        e.target = SimpleNamespace(exists=True)
        r = e.rt["exit"] = UpRT(3, "config", "target")
        now = time.time()
        good = {"at": now - 60, "_owner": "anna", "_endpoint": "192.0.2.2", "tls": [2, 2], "latency_ms": 35}
        failed = {**good, "at": now - 30, "tls": [0, 2], "latency_ms": None}
        with mock.patch("app.engine.tunnels.config.DRY_RUN", False), mock.patch.object(state, "engine", e):
            r.group_probes = (good,)
            e._update_group_health(None, st)
            self.assertNotIn("_endpoint", state._quality_row(u, "anna")["probe"])
            e.node_health = {"hold": True}
            r.group_probes = (failed, failed)
            e._update_group_health(None, st)
            self.assertTrue(e._group_exit_available(st, u, ()))
            self.assertEqual(state._quality_row(u, "anna")["probe"]["tls"], [0, 2])
            e.node_health = {"hold": False}
            e._exit_quality_since = now - 20
            r.group_probes = (failed, {**failed, "at": now - 10})
            e._update_group_health(None, st)
            self.assertTrue(e._group_exit_available(st, u, ()))
            r.group_probes = ({**failed, "at": now - 10}, {**failed, "at": now})
            e._update_group_health(None, st)
            self.assertFalse(e._group_exit_available(st, u, ()))
            u["owner"] = "boris"
            e._update_group_health(None, st)
            self.assertIsNone(state._quality_row(u, "boris")["probe"])
            next_owner = {**good, "_owner": "boris", "at": now}
            r.group_probes = (next_owner, next_owner)
            e._update_group_health(None, st)
            self.assertEqual(state._quality_row(u, "boris")["status"], "stable")
        events = e.exit_journal.history(time.time(), 7, 0, 10, lambda row: row)
        self.assertEqual([(event["owner"], event["status"]) for event in events], [("anna", "unreachable")])

    def test_quality_row_shows_the_timestamp_of_the_expected_transport(self):
        target = SimpleNamespace(exists=True)
        health = {"exit": {"state": "up", "handshake_age": 30, "handshake_at": 300}}
        e = SimpleNamespace(target=target, health=health, rt={})
        u = {"id": "exit", "name": "Exit", "owner": "anna"}
        with mock.patch.object(state, "engine", e):
            self.assertEqual(state._quality_row(u, "anna")["transport"],
                             {"kind": "awg", "state": "up", "at": 300})
            health["exit"] = {"kind": "socks5", "state": "stale", "check_at": 250}
            self.assertEqual(state._quality_row(u, "anna")["transport"],
                             {"kind": "socks5", "state": "stale", "at": 250})
            self.assertIsNone(state._quality_row({**u, "enabled": False}, "anna")["transport"])

    def test_group_health_ignores_samples_for_the_previous_endpoint(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        st = e.store.snapshot()
        st["upstreams"] = [{"id": "exit", "name": "Exit", "num": 3, "owner": "anna"}]
        health = {"healthy": True, "state": "up", "endpoint": "192.0.2.2:51820"}
        e.health = {"exit": health}
        r = e.rt["exit"] = UpRT(3, "config", "target")
        probe = {"at": time.time() - 3, "_owner": "anna", "_endpoint": "192.0.2.1", "tls": [0, 2]}
        r.group_probes = (probe, {**probe, "at": probe["at"] + 1})
        with mock.patch("app.engine.tunnels.config.DRY_RUN", False):
            e._update_group_health(None, st)
        self.assertEqual(health["group_quality"], "checking")
        self.assertIsNone(health["path_probe"])
        self.assertFalse(e.exit_journal.history(time.time(), 7, 0, 10, lambda row: row))

    def test_unobserved_icmp_does_not_flag_a_working_exit(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        st = e.store.snapshot()
        u = {"id": "exit", "name": "Exit", "num": 3, "owner": "anna", "verified": True}
        st["upstreams"] = [u]
        e.health = {"exit": {"healthy": True, "state": "up"}}
        e.target = SimpleNamespace(exists=True)
        r = e.rt["exit"] = UpRT(3, "config", "target")
        at = time.time() - 3
        probe = {"at": at, "endpoint": [0, 4], "latency_ms": 35, "tls": [2, 2],
                 "udp": [[3, 3], [3, 3]], "endpoint_loss_pct": None, "udp_loss_pct": 0}
        icmp = {**probe, "_owner": "anna", "_endpoint": ""}
        with mock.patch("app.engine.tunnels.config.DRY_RUN", False), mock.patch.object(state, "engine", e):
            r.group_probes = (probe, probe)
            r.group_icmp_probes = (icmp,)
            e._update_group_health(None, st)
            row = state._quality_row(u, "anna")
            self.assertEqual(row["status"], "stable")
            self.assertEqual(row["issues"], [])
            self.assertEqual(row["probe"]["endpoint"], [0, 4])
            self.assertNotIn("probe_warning", state._visible_group_exits(st, "anna")[0][0])
            self.assertEqual(e.exit_journal.history(time.time(), 7, 0, 10, lambda row: row), [])

            measured_loss = {**probe, "endpoint_loss_pct": 100}
            r.group_probes = (measured_loss, measured_loss)
            failed_icmp = {**icmp, "endpoint_loss_pct": 100}
            r.group_icmp_probes = (failed_icmp,)
            e._update_group_health(None, st)
            self.assertEqual(e.exit_journal.history(time.time(), 7, 0, 10, lambda row: row), [])

            r.group_icmp_probes = ({**failed_icmp, "at": at - GROUP_ICMP_MIN_INTERVAL}, failed_icmp)
            e._update_group_health(None, st)
            self.assertEqual(state._quality_row(u, "anna")["issues"], ["endpoint"])
            self.assertNotIn("probe_warning", state._visible_group_exits(st, "anna")[0][0])

            # Compare exactly adjacent 150 s cells even when at is the last second of its cell.
            next_at = at + 150
            r.group_probes = (measured_loss, {**probe, "at": next_at, "endpoint": None})
            with mock.patch("app.engine.tunnels.time.time", return_value=next_at):
                e._update_group_health(None, st)
            row = state._quality_row(u, "anna")
            self.assertEqual(row["status"], "stable")
            self.assertIsNone(row["probe"]["endpoint"])
            self.assertEqual(row["icmp_probe"]["at"], at)
            self.assertEqual(row["issues"], ["endpoint"])
            slots = e.exit_availability.view("exit", "anna", "hour", next_at)["intervals"]
            self.assertEqual(slots[-2]["signals"][1], [0, 0, 0, 1])
            self.assertEqual(slots[-1]["signals"][1], [1, 0, 0, 0])
        event, = e.exit_journal.history(time.time(), 7, 0, 10, lambda row: row)
        self.assertEqual((event["signal"], event["status"]), ("endpoint", "lossy"))
        self.assertEqual(event["probe"]["tls"], [2, 2])
        self.assertNotIn("_endpoint", event["probe"])

    def test_quality_journal_records_incidents_and_recovery_without_client_moves(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        st = e.store.snapshot()
        st["upstreams"] = [{"id": "exit", "name": "Exit", "num": 3}]
        e.health = {"exit": {"healthy": True, "state": "up"}}
        r = e.rt["exit"] = UpRT(3, "config", "target")
        sample = {"at": time.time() - 3, "latency_ms": 35, "tls": [1, 2], "udp": [[2, 3], [2, 3]],
                  "udp_loss_pct": 33}
        with mock.patch("app.engine.tunnels.config.DRY_RUN", False):
            healthy = {**sample, "tls": [2, 2], "udp": [[3, 3], [3, 3]], "udp_loss_pct": 0}
            r.group_probes = (healthy,)
            e._update_group_health(None, st)
            partial = {**healthy, "endpoint": [3, 4], "tls": [1, 2], "udp": [[2, 3], [3, 3]]}
            r.group_probes = (healthy, partial)
            e._update_group_health(None, st)
            self.assertEqual(e.health["exit"]["group_quality"], "stable")
            self.assertEqual(e.health["exit"]["probe_issues"], ["endpoint", "tls", "udp"])
            r.group_probes = (sample, sample)
            e._update_group_health(None, st)
            e._update_group_health(None, st)
            # A restart during an open incident must not create another onset.
            e = Engine(e.store)
            self.addCleanup(e.exit_availability.close)
            e.health = {"exit": {"healthy": True, "state": "up"}}
            e.rt["exit"] = r
            e._update_group_health(None, st)
            r.group_probes = (healthy, healthy)
            e._update_group_health(None, st)
            r.group_probes = ({**partial, "at": 0},)
            e._update_group_health(None, st)
            self.assertIsNone(e.health["exit"]["path_probe"])
            self.assertEqual(e.health["exit"]["probe_issues"], [])
            self.assertTrue(e._group_exit_available(st, st["upstreams"][0], ()))
            e.target = SimpleNamespace(exists=True)
            with mock.patch.object(state, "engine", e):
                self.assertEqual(state._quality_row(st["upstreams"][0], None)["status"], "checking")
        history = e.exit_journal.history(time.time(), 7, 0, 10, lambda row: row)
        self.assertEqual([(row["status"], row["previous"]) for row in history],
                         [("stable", "lossy"), ("lossy", "stable")])

    def test_local_load_condition_expires_and_counters_are_admin_only(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        st = e.store.snapshot()
        u = {"id": "exit", "name": "Exit", "num": 3, "owner": "alice", "rate_down": 100}
        st["upstreams"] = [u]
        e.target = SimpleNamespace(exists=True)
        e.health = {"exit": {"healthy": True, "state": "up"}}
        r = e.rt["exit"] = UpRT(3, "config", "target")
        at = time.time()
        probe = {"at": at, "_owner": "alice", "_endpoint": "", "latency_ms": 71, "tls": [2, 2],
                 "udp": [[2, 3], [3, 3]], "_load": {"rx_mbps": 86, "cpu": 12, "softirq": 3}}
        r.group_probes = (probe,)
        with mock.patch("app.engine.tunnels.config.DRY_RUN", False), mock.patch.object(state, "engine", e):
            e._update_group_health(None, st)
            row = state._quality_row(u, "alice")
            self.assertEqual((row["status"], row["condition"]), ("stable", "loaded"))
            self.assertNotIn("cpu", json.dumps(row))
            self.assertEqual(state._quality_row(u, None)["load"]["cpu"], 12)
            history = e.exit_availability.interval_details("exit", "alice", int(at) // 150 * 150, 150, at)
            self.assertEqual(history[-1]["state"], 1)
            state._hide_host_load(history)
            self.assertNotIn("softirq", json.dumps(history))
            with mock.patch("app.engine.tunnels.time.time", return_value=at + 90):
                e._update_group_health(None, st)
            self.assertNotIn("condition", state._quality_row(u, "alice"))
            self.assertEqual(e.exit_journal.history(at, 7, 0, 10, lambda row: row), [])

    def test_repeated_delay_is_compared_at_matching_load_and_uncertain_checks_are_neutral(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        self.addCleanup(e.exit_availability.close)
        st = e.store.snapshot()
        u = {"id": "exit", "name": "Exit", "num": 3, "owner": "alice", "rate_down": 100, "rate_up": 50}
        st["upstreams"] = [u]
        e.health = {"exit": {"healthy": True, "state": "up"}}
        r = e.rt["exit"] = UpRT(3, "config", "target")
        start = int(time.time()) // 150 * 150
        self.enterContext(mock.patch("app.engine.tunnels.config.DRY_RUN", False))

        def step(n, ms=50, rx=10, *, silent=False, cpu=12):
            now = start + n * 30
            result = {"observed": now, "latency_ms": ms, "tls": [0 if ms is None else 2, 2],
                      "udp": [[0, 3], [0, 3]] if silent else [[3, 3], [3, 3]], "endpoint": None,
                      "load": {"rx_mbps": rx, "tx_mbps": 1, "duration_ms": 200, "cpu": cpu}}
            r.probe_caps = (100, 50)
            with mock.patch("app.engine.tunnels.time.time", return_value=now):
                TunnelsMixin._record_probe(r, "", "alice", False, result)
                e._update_group_health(None, st)
            health = e.health["exit"]
            return health["group_quality"], health["condition"]

        for n in range(8):
            self.assertEqual(step(n), ("stable", None))
        for n in (8, 9):
            self.assertEqual(step(n, 260, 55), ("stable", None))
        self.assertEqual(step(10, 260, 91), ("stable", "loaded"))
        self.assertEqual(step(11, 260, 10, cpu=90), ("stable", "node_loaded"))
        self.assertEqual(step(12, 260), ("stable", None))
        self.assertEqual(step(13, 260), ("slow", None))
        self.assertEqual(step(14), ("slow", None))
        self.assertEqual(step(15), ("stable", None))
        self.assertEqual(step(16, silent=True), ("stable", None))
        self.assertEqual(step(17, silent=True), ("stable", "udp_unknown"))
        self.assertEqual(step(18, None, silent=True), ("stable", "checking"))
        self.assertEqual(step(19), ("stable", None))
        history = e.exit_availability.interval_details("exit", "alice", start + 450, 150, start + 570)
        self.assertEqual([row["state"] for row in history], [1, 1, 2, 0, 1])
        self.assertEqual(history[3]["sample"]["probe"]["tls"], [0, 2])
        previous = e.exit_availability.interval_details("exit", "alice", start + 300, 150, start + 570)
        self.assertEqual([row["state"] for row in previous], [1, 1, 0, 2, 1])
        self.assertEqual(previous[3]["sample"]["threshold_ms"], 150)
        self.assertEqual([row["status"] for row in e.exit_journal.history(start + 570, 7, 0, 10, lambda row: row)],
                         ["stable", "slow"])

    def test_isolated_udp_misses_remain_visible_without_a_path_incident(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        st = e.store.snapshot()
        st["upstreams"] = [{"id": "exit", "name": "Exit", "num": 3, "owner": "alice"}]
        at = time.time()
        e.health = {"exit": {"healthy": True, "state": "up", "handshake_age": 30, "handshake_at": at - 30}}
        r = e.rt["exit"] = UpRT(3, "config", "target")
        probe = {"at": at, "latency_ms": 36, "tls": [2, 2], "udp": [[0, 3], [0, 3]],
                 "udp_loss_pct": 100, "_owner": "alice", "_endpoint": ""}
        r.group_probes = ({**probe, "at": at - 30}, probe)
        with mock.patch("app.engine.tunnels.config.DRY_RUN", False):
            e._update_group_health(None, st)
        self.assertEqual(e.health["exit"]["group_quality"], "stable")
        self.assertEqual(e.health["exit"]["probe_issues"], ["udp"])
        self.assertEqual(e.exit_journal.history(at, 7, 0, 10, lambda row: row), [])

        restored = Engine(e.store).exit_availability.view("exit", "alice", "hour", at)
        latest = restored["intervals"][-1]
        self.assertEqual(latest["overall"], [0, 0, 1, 0])
        self.assertEqual(latest["sample"], {
            "probe": {key: value for key, value in probe.items() if not key.startswith("_")},
            "transport": {"kind": "awg", "state": "up", "at": at - 30},
            "issues": ["udp"], "udp_enabled": True, "condition": "udp_unknown",
        })

    def test_system_diagnostic_uses_the_effective_fallback_exit(self):
        data = self.enterContext(tempfile.TemporaryDirectory())
        e = Engine(Store(os.path.join(data, "state.json")))
        e.target = mock.Mock()
        e.target.ns.return_value = SimpleNamespace(stdout='{"ok": true, "latency_ms": 36}')
        st = e.store.snapshot()
        st["upstreams"] = [{"id": "mine", "num": 3, "owner": "anna", "fallback": "up:foreign"},
                           {"id": "foreign", "num": 4, "owner": "boris"}]
        e.health = {"mine": {"state": "down"}, "foreign": {"healthy": True}}
        with (mock.patch.object(e.store, "snapshot", return_value=st),
              mock.patch.object(e, "parsed", return_value=SimpleNamespace(kind="socks5")),
              mock.patch("app.engine.diag.config.DRY_RUN", False),
              mock.patch("app.engine.diag.awgconf.resolve_many", return_value={})):
            self.assertEqual(e.probe("up:mine")["via"], 4)
            self.assertEqual(e.target.ns.call_args.args[0][2:], [str(nftgen.mark_for(4)), "--udp"])

    def test_tuning_validated_without_changing_legacy_defaults(self):
        st = {"upstreams": []}
        self.assertEqual(checks.balance(st, {"on": True}), {"on": True, "skip": []})
        self.assertEqual(checks.balance(st, {"group_load": 90})["group_load"], 90)
        with self.assertRaises(HTTPError) as err:
            checks.balance(st, {"group_samples": 0})
        self.assertEqual(err.exception.field, "group_samples")

    def test_owned_exit_quota_is_soft(self):
        self.assertIsNone(TunnelsMixin.quota_target({"owner": "anna", "quota_action": "block"}))
        self.assertEqual(TunnelsMixin.quota_target({"quota_action": "block"}), "block")

    def test_preferred_exit_gets_larger_share_and_standby_is_scoped_to_owner(self):
        stats = balance.Balancer()
        exits = [self.member("a", "anna"), self.member("b", "anna"), self.member("c", "anna")]
        exits[1]["preference"] = "preferred"
        exits[2]["preference"] = "standby"
        owners = {str(pk): "anna" for pk in range(12)}
        plan = balance.GroupBalancer().plan(exits, owners, stats, .85, 0)
        self.assertEqual(sorted(plan.values()), ["a"] * 4 + ["b"] * 8)
        stats.exit_rate = {"a": [0, 11_000_000], "b": [11_000_000, 0]}
        guests = {"guest": "boris", "owner": "anna"}
        self.assertEqual(balance.GroupBalancer().plan(exits, guests, stats, .85, 0), {"guest": "c", "owner": "c"})

    def test_enabling_standby_moves_existing_clients_away_gradually(self):
        balancer, stats = balance.GroupBalancer(), balance.Balancer()
        exits = [self.member("a", "anna"), self.member("b", "anna")]
        owners = {str(pk): "anna" for pk in range(4)}
        self.assertEqual(list(balancer.plan(exits, owners, stats, .85, 0).values()).count("a"), 2)
        exits[0]["preference"] = "standby"
        self.assertEqual(list(balancer.plan(exits, owners, stats, .85, 1).values()).count("a"), 1)
        self.assertEqual(list(balancer.plan(exits, owners, stats, .85, 2).values()).count("a"), 1)
        self.assertEqual(set(balancer.plan(exits, owners, stats, .85, balance.STEP + 1).values()), {"b"})

    def test_guests_use_both_exits_even_if_owner_marks_one_as_standby(self):
        a, b = self.member("a", "anna"), self.member("b", "anna")
        b["preference"] = "standby"
        owners = {str(pk): "boris" for pk in range(8)}
        plan = balance.GroupBalancer().plan([a, b], owners, balance.Balancer(), .85, 0)
        self.assertEqual(sorted(plan.values()), ["a"] * 4 + ["b"] * 4)

    def test_return_from_foreign_exit_waits_for_headroom(self):
        stats, pool = balance.Balancer(), balance.GroupBalancer()
        home, reserve = self.member("home", "anna"), self.member("reserve", "boris")
        owners = {"p": "anna"}
        self.assertEqual(pool.plan([reserve], owners, stats, .85, 0), {"p": "reserve"})
        stats.exit_rate["home"] = [0, 10_250_000]  # 82 %: под порогом 85 %, но близко к нему
        self.assertEqual(pool.plan([home, reserve], owners, stats, .85, 30), {"p": "reserve"})
        stats.exit_rate["home"] = [0, 9_500_000]
        self.assertEqual(pool.plan([home, reserve], owners, stats, .85, 40), {"p": "home"})

    def test_pool_invariants_across_ten_fault_and_recovery_sequences(self):
        for seed in range(10):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                pool, stats = balance.GroupBalancer(), balance.Balancer()
                members = [self.member(f"u{i}", "anna" if i < 3 else "boris") for i in range(6)]
                for u in members:
                    u["preference"] = rng.choice(balance.GROUP_PREFERENCES)
                for step in range(30):
                    active = [m for m in members if rng.random() > .35]
                    for m in active:
                        m["quality"] = rng.choice(("stable", "stable", "slow"))
                        m["quota_used"] = rng.choice((0, .5, 1))
                    stats.exit_rate = {m["id"]: [rng.randrange(0, 13_000_000), rng.randrange(0, 13_000_000)] for m in active}
                    owners = {str(pk): rng.choice(("anna", "boris")) for pk in range(20) if rng.random() > .25}
                    result = pool.plan(active, owners, stats, .85, step * 20)
                    stable = {m["id"] for m in active if m["quality"] == "stable"}
                    self.assertEqual(set(result), set(owners) if active else set())
                    self.assertLessEqual(set(result.values()), stable or {m["id"] for m in active})

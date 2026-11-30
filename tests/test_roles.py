"""Сессии администраторов и изоляция групп."""
import os
import random
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("DRY_RUN", "1")
os.environ.setdefault("PANEL_PASSWORD", "test-password")

from app import balance, checks, nftgen, totp  # noqa: E402
from app.api import auth, backup, clients, exits, state  # noqa: E402
from app.engine import Engine, sni  # noqa: E402
from app.engine.common import HelperRT, UpRT  # noqa: E402
from app.engine.routes import RoutesMixin  # noqa: E402
from app.engine.speed import SpeedMixin  # noqa: E402
from app.engine.tunnels import TunnelsMixin  # noqa: E402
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
                          (exits.edit_upstream, "exit"), (state.get_state, "session"), (backup.get_backup, None)):
            self.assertEqual(auth.app.scopes.get(fn), scope)
        for scope, params in (("client", {"pk": "own"}), ("exit", {"uid": "u1"}), ("create-client", {})):
            req = self.request(scope, **params)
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

    def test_account_directory_is_only_in_system_state(self):
        expected = [{"username": "anna", "enabled": True, "totp": False}]
        self.assertEqual(auth.accounts(None)["accounts"], expected)
        with mock.patch.object(state, "store", self.store):
            self.assertEqual(state.get_state(None)["accounts"], expected)
            req = self.request("session")
            auth.auth_mw(req)
            self.assertNotIn("accounts", state.get_state(req))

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
        st["limits"] = {"own": {"rate_up": 25}}
        with mock.patch("app.engine.speed.shaping.plan") as plan:
            mixin.shaping_plan(SimpleNamespace(iface="awg0", key="demo"), st)
        self.assertEqual(plan.call_args.args[2], {"10.8.1.2": {"down": 200, "up": 25}})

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
                                     ("mine", {"pool_access": None}, "anna"), ("mine", {"enabled": False}, "anna"),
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

    def test_backup_preserves_pool_access_and_fixed_exit(self):
        from test_api import good_state

        st = good_state()
        pk = next(iter(st["clients"]))
        u = st["upstreams"][0]
        u["pool_access"] = {"scope": "selected", "clients": [pk]}
        st["clients"][pk]["fixed_exit"] = u["id"]
        restored = backup.clean_backup_state(st)
        self.assertEqual(restored["upstreams"][0]["pool_access"], u["pool_access"])
        self.assertEqual(restored["clients"][pk]["fixed_exit"], u["id"])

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
        self.store.mutate(lambda st: backup.restore_state(st, backup.clean_backup_state(saved)))
        self.assertTrue(all(u["pool_access"]["scope"] == "owner" for u in self.store.snapshot()["upstreams"]))

        target = self.enterContext(tempfile.TemporaryDirectory())
        fresh = Store(os.path.join(target, "state.json"))
        fresh.mutate(lambda st: backup.restore_state(st, backup.clean_backup_state(saved)))
        restored = fresh.snapshot()
        self.assertNotIn("pool_access_backup", restored)
        self.assertEqual([u["pool_access"] for u in restored["upstreams"]],
                         [{"scope": "selected", "clients": [system_key]}, {"scope": "selected", "clients": [group_key]}])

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
            pin("system", None)
            self.assertEqual(self.store.snapshot()["clients"][pk]["fixed_exit"], "system")
            pin(None, "anna")
        restored = self.store.snapshot()["clients"][pk]
        self.assertEqual((restored["note"], restored["outbound"], restored["rules_mode"]), ("keep", "direct", "inherit"))
        self.assertNotIn("fixed_exit", restored)

    def test_pool_overview_shows_only_allowed_exits_and_public_metadata(self):
        st = self.store.snapshot()
        st["client_owners"] = {"peer": "anna", "another": "boris"}
        selected = lambda pk: {"scope": "selected", "clients": [pk]}
        st["upstreams"] = [
            {"id": "shared", "num": 1, "name": "Shared", "config": "sensitive", "rate_down": 50,
             "rate_up": 10, "quota": 100, "owner": "boris", "verified": True},
            {"id": "private", "num": 2, "name": "Hidden", "pool_access": selected("another")},
            {"id": "mine", "num": 3, "name": "Selected", "pool_access": selected("peer")},
            {"id": "skip", "num": 4, "name": "Excluded"},
        ]
        st["routing"]["balance"] = {"skip": ["skip"]}
        with (mock.patch.object(state.engine, "rt", {"shared": object()}),
              mock.patch.object(state.engine, "health", {"shared": {"healthy": True, "group_quality": "slow"}}),
              mock.patch.object(state.engine.traffic, "out_used", return_value=115)):
            rows = state._pool_overview(st, "anna")
        self.assertEqual(rows, [
            {"name": "Shared", "status": "slow", "rate_down": 50, "rate_up": 10, "remaining": 0},
            {"name": "Selected", "status": "unavailable", "rate_down": None, "rate_up": None, "remaining": None},
        ])

    def test_group_client_traffic_does_not_disclose_other_groups_exit_ids(self):
        def seed(st):
            st["client_owners"] = {"peer": "anna"}
            st["upstreams"] = [{"id": "mine", "num": 1, "owner": "anna"},
                               {"id": "foreign", "num": 2, "owner": "boris"}]
        self.store.mutate(seed)
        traffic = {"month_rx": 30, "by_out": {"mine": [10, 5], "foreign": [20, 1]}}
        with (mock.patch.object(state.engine, "clients", [{"ip": "10.8.1.2", "public_key": "peer"}]),
              mock.patch.object(state.engine, "default_out", return_value="up:foreign"),
              mock.patch.object(state.engine.traffic, "view", return_value=traffic)):
            group, = state._client_rows(self.store.snapshot(), "anna")
        self.assertTrue(group["shared_exit"])
        self.assertEqual(group["traffic"]["by_out"], {"mine": [10, 5]})
        self.assertEqual(group["traffic"]["month_rx"], 30)

    def test_only_explicit_group_routes_are_enabled(self):
        expected = {
            "session": {"get_state", "logout", "totp_setup", "totp_enable", "totp_disable", "get_cps", "add_upstream"},
            "create-client": {"add_user"},
            "client": {"put_limits", "create_share", "renew_share", "delete_share", "put_client", "put_client_cps",
                       "put_client_host", "edit_user", "del_user", "user_config", "user_config_variant", "put_client_dns"},
            "exit": {"get_upstream_config", "edit_upstream", "del_upstream"},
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
                         {"username": "anna", "enabled": False, "totp": False})
        self.request(auth.edit_account, {"enabled": True}, system, params={"username": "anna"})
        result, cookie = self.request(auth.login, {"username": "anna", "password": data["password"]})
        self.assertTrue(result["ok"])
        self.assertEqual(auth.session_account(cookie), "anna")


class GroupRoutingTest(unittest.TestCase):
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
        r.health["mine"] = {"state": "down"}
        self.assertEqual(r.default_out(st, "peer", pol), "block")
        st["upstreams"].clear()
        self.assertEqual(r.default_out(st, "peer", pol), "block")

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


class SharedPoolTest(unittest.TestCase):
    @staticmethod
    def member(uid, owner, quality="stable", quota=0):
        return {"id": uid, "owner": owner, "up": 100, "down": 100, "quality": quality, "quota_used": quota}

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

    def test_probe_is_restricted_to_the_exit_interface_and_mark(self):
        r = UpRT(3, "config", "target")
        target = mock.Mock()
        target.ns.return_value = SimpleNamespace(returncode=0, stdout='{"latency_ms": 123}')
        TunnelsMixin._probe_group_exit(target, r)
        self.assertEqual(r.group_probes, (123,))
        self.assertEqual(target.ns.call_args.args[0][2:], [str(nftgen.mark_for(3)), "--health", r.iface])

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

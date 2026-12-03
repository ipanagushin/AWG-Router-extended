import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("DRY_RUN", "1")
os.environ.setdefault("PANEL_PASSWORD", "test-password")

from app import group_access, limits
from app.api import backup, clients, exits, state
from app.engine import Engine
from app.store import Store
from app.traffic import month_key
from app.web import HTTPError


class GroupExitAccessTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(os.path.join(directory, "state.json"))
        self.engine = Engine(self.store)
        self.now = 2_000_000_000
        self.day = group_access.DAY
        self.store.mutate(lambda st: st.update(
            panel_accounts={"anna": {"enabled": True}, "boris": {"enabled": True}},
            client_owners={"active": "anna", "manual": "anna", "quota": "anna", "ghost": "boris"},
            limits={"quota": {"quota": 1, "period": "total", "auto_off": "quota:total"}},
        ))
        self.engine.clients = [{"public_key": key, "enabled": enabled} for key, enabled in
                               (("active", True), ("manual", False), ("quota", False), ("system", True))]
        self.switch = self.enterContext(mock.patch.object(self.engine.srv, "set_enabled_many", side_effect=self.set_enabled))
        self.engine.traffic.data["quota"] = {"total": [2, 0]}
        self.own = {"id": "ua", "num": 1, "name": "Own", "owner": "anna", "verified": True, "fallback": "block"}
        self.other = {"id": "ub", "num": 2, "name": "Other", "owner": "anna", "verified": True, "fallback": "block"}

    def set_enabled(self, wanted):
        for row in self.engine.clients:
            if row["public_key"] in wanted:
                row["enabled"] = wanted[row["public_key"]]
        return set(wanted)

    def add_exits(self, *rows):
        self.store.mutate(lambda st: st["upstreams"].extend(rows))
        for row in rows:
            self.engine.rt[row["id"]] = object()
            self.engine.health[row["id"]] = {"healthy": True, "group_quality": "stable"}

    def run_at(self, offset):
        group_access.reconcile(self.engine, self.now + offset)

    def warning_at(self, offset):
        return group_access.warning(self.store.snapshot(), "anna", self.now + offset)

    def enabled(self):
        return {row["public_key"] for row in self.engine.clients if row["enabled"]}

    def test_upgrade_with_no_exit_waits_full_grace_and_only_restores_its_own_suspension(self):
        self.run_at(0)
        self.assertNotIn("boris", self.store.snapshot()["group_exit_outages"])
        self.assertIsNone(self.warning_at(self.day - 1))
        self.assertEqual(self.warning_at(self.day),
                         {"reason": "missing", "deadline": self.now + self.day * 8, "suspended": False})
        self.run_at(self.day * 8 - 1)
        self.switch.assert_not_called()
        self.run_at(self.day * 8)
        self.switch.assert_called_once_with({"active": False})
        self.assertEqual(self.enabled(), {"system"})
        self.assertEqual(self.store.snapshot()["limits"]["active"]["auto_off"], group_access.AUTO_OFF)
        self.add_exits(self.own)
        self.run_at(self.day * 8 + 1)
        self.assertEqual(self.enabled(), {"active", "system"})
        self.assertIsNone(self.warning_at(self.day * 8 + 1))
        self.assertNotIn("active", self.store.snapshot()["limits"])
        self.assertEqual(self.store.snapshot()["limits"]["quota"]["auto_off"], "quota:total")

    def test_recovery_and_another_own_exit_reset_the_timer(self):
        self.add_exits(self.own, self.other)
        self.engine.health["ua"]["healthy"] = False
        self.run_at(0)
        self.assertNotIn("group_exit_outages", self.store.snapshot())
        self.engine.health["ub"]["healthy"] = False
        self.run_at(1)
        self.assertIsNone(self.warning_at(self.day))
        self.engine.health["ua"] = {"healthy": True, "group_quality": "slow"}
        self.run_at(self.day)
        self.assertNotIn("group_exit_outages", self.store.snapshot())
        self.engine.health["ua"]["healthy"] = False
        self.run_at(self.day + 1)
        self.assertEqual(self.warning_at(self.day * 2 + 1)["deadline"], self.now + self.day * 9 + 1)
        self.switch.assert_not_called()

    def test_deleting_last_available_exit_starts_two_hour_grace_only_once(self):
        self.add_exits(self.own, self.other)
        request = SimpleNamespace(account="anna", json=lambda: {})
        with (mock.patch.object(exits, "engine", self.engine), mock.patch.object(exits, "store", self.store),
              mock.patch.object(exits.time, "time", return_value=self.now)):
            exits.del_upstream(request, "ua")
            self.assertNotIn("group_exit_outages", self.store.snapshot())
            exits.del_upstream(request, "ub")
        grace = group_access.REMOVAL_GRACE
        self.assertIsNone(self.warning_at(grace - 1))
        self.assertEqual(self.warning_at(grace),
                         {"reason": "removed", "deadline": self.now + grace + 7 * self.day, "suspended": False})
        self.run_at(grace + 7 * self.day - 1)
        self.switch.assert_not_called()
        self.run_at(grace + 7 * self.day)
        self.switch.assert_called_once_with({"active": False})

    def test_removal_cannot_extend_existing_shorter_deadline(self):
        self.add_exits(self.own)
        self.engine.health["ua"]["healthy"] = False
        self.run_at(0)
        self.store.mutate(lambda st: (st["upstreams"].clear(), group_access.removed(
            self.engine, st, "anna", self.now + self.day - 60)))
        self.assertEqual(self.warning_at(self.day)["reason"], "unavailable")

    def test_revoking_last_granted_exit_does_not_remove_pool_access_before_pause(self):
        u = {**self.own, "owner": "boris", "shared_groups": ["anna"], "rate_down": 50, "rate_up": 25}
        self.add_exits(u)
        self.assertTrue(group_access.can_create(self.engine, self.store.snapshot(), "anna"))
        self.run_at(0)
        self.assertIsNone(self.warning_at(0))
        request = SimpleNamespace(account=None, json=lambda: {
            "group": "anna", "enabled": False, "expected_revision": None})
        with (mock.patch.object(exits, "engine", self.engine), mock.patch.object(exits, "store", self.store),
              mock.patch.object(exits.time, "time", return_value=self.now)):
            exits.edit_exit_sharing(request, "ua")
        st = self.store.snapshot()
        self.assertFalse(group_access.can_create(self.engine, st, "anna"))
        self.assertEqual(Store.group_default_rates(st)["anna"], {"rate_down": 50, "rate_up": 25})
        self.assertTrue(Store.pool_allows(st["upstreams"][0], "active", "anna"))
        self.assertIsNone(self.warning_at(0))
        self.assertTrue(group_access.warning(st, "anna", self.now, include_revoked_grace=True)["early"])
        deadline = group_access.REMOVAL_GRACE + self.day * 7
        self.assertEqual(self.warning_at(deadline - 1)["reason"], "revoked")
        self.run_at(deadline - 1)
        self.assertIn("active", self.enabled())
        self.run_at(deadline)
        self.assertNotIn("active", self.enabled())
        self.store.mutate(lambda st: st["upstreams"][0].update(shared_groups=["anna"]))
        self.run_at(deadline + 1)
        self.assertIn("active", self.enabled())
        self.assertNotIn("manual", self.enabled())
        self.assertNotIn("quota", self.enabled())

    def test_shared_rate_limit_survives_revocation_when_group_can_use_pool(self):
        u = {**self.own, "owner": "boris", "shared_groups": ["anna"], "rate_down": 50, "rate_up": 25}
        self.add_exits(u)
        self.store.mutate(lambda st: st["panel_accounts"]["anna"].update(allow_no_exit=True))
        request = SimpleNamespace(account=None, json=lambda: {
            "group": "anna", "enabled": False, "expected_revision": None})
        with (mock.patch.object(exits, "engine", self.engine), mock.patch.object(exits, "store", self.store)):
            exits.edit_exit_sharing(request, "ua")
        self.assertEqual(Store.group_default_rates(self.store.snapshot())["anna"], {"rate_down": 50, "rate_up": 25})
        self.assertTrue(group_access.can_create(self.engine, self.store.snapshot(), "anna"))

    def test_disabled_exit_is_reported_as_disabled(self):
        self.add_exits({**self.own, "enabled": False})
        self.run_at(0)
        self.assertEqual(self.warning_at(self.day)["reason"], "disabled")

    def test_owner_toggling_last_available_exit_starts_quiet_period_and_recovers(self):
        self.add_exits(self.own, self.other)
        with (mock.patch.object(exits, "engine", self.engine), mock.patch.object(exits, "store", self.store)):
            def toggle(uid, enabled):
                exits.edit_upstream(SimpleNamespace(account="anna", json=lambda: {"enabled": enabled}), uid)

            toggle("ua", False)
            self.run_at(0)
            self.assertFalse(self.store.snapshot().get("group_exit_outages"))
            toggle("ub", False)
            self.run_at(0)
            self.assertFalse(group_access.can_create(self.engine, self.store.snapshot(), "anna"))
            self.assertIsNone(self.warning_at(self.day - 1))
            self.assertEqual(self.warning_at(self.day)["reason"], "disabled")
            self.run_at(self.day * 8 - 1)
            self.assertEqual(self.enabled(), {"active", "system"})

            toggle("ua", True)
            self.run_at(self.day * 8)
            self.assertIsNone(self.warning_at(self.day * 8))
            self.assertEqual(self.enabled(), {"active", "system"})
            self.switch.assert_not_called()

    def test_dashboard_counts_distinct_clients_on_enabled_owned_exits(self):
        self.add_exits(self.own, self.other,
                       {**self.own, "id": "uc", "num": 3, "enabled": False},
                       {**self.own, "id": "ud", "num": 4, "owner": "boris"})
        self.engine.recent_client_exits = {
            "active": ["ua", "ub", "ud"], "guest": ["ua", "ub", "ua"],
            "system": ["ub"], "elsewhere": ["ud"], "only_stopped": ["uc"],
        }
        with (mock.patch.object(state, "engine", self.engine),
              mock.patch.object(self.engine.balance_journal, "summary", return_value={}),
              mock.patch.object(self.engine.balance_journal, "exit_activity", return_value=({}, []))):
            st = self.store.snapshot()
            st["client_owners"]["guest"] = "boris"
            self.engine.acct_state = "ok"
            self.assertEqual(state._balance_overview(st, "anna")["owned_exit_clients"], {"own": 1, "guests": 2})
            self.assertNotIn("owned_exit_clients", state._balance_overview(st, None))
            self.engine.acct_state = "off"
            self.assertEqual(state._balance_overview(st, "anna")["owned_exit_clients"], {"own": None, "guests": None})

    def test_exception_restores_suspended_clients_and_strict_mode_starts_fresh(self):
        self.run_at(0)
        self.run_at(self.day * 8)
        self.store.mutate(lambda st: st["panel_accounts"]["anna"].update(allow_no_exit=True))
        self.run_at(self.day * 9)
        self.assertEqual(self.enabled(), {"active", "system"})
        self.assertNotIn("group_exit_outages", self.store.snapshot())
        self.assertTrue(group_access.can_create(self.engine, self.store.snapshot(), "anna"))
        self.store.mutate(lambda st: st["panel_accounts"]["anna"].update(allow_no_exit=False))
        self.run_at(self.day * 10)
        self.assertIsNone(self.warning_at(self.day * 11 - 1))
        self.assertFalse(group_access.can_create(self.engine, self.store.snapshot(), "anna"))
        self.assertFalse(self.warning_at(self.day * 11)["suspended"])

    def test_restart_waits_for_check_before_using_an_overdue_timer(self):
        self.run_at(0)
        self.store = self.engine.store = Store(self.store.path)
        self.add_exits(self.own)
        self.engine.group_access_ready_at = self.now + self.day * 9 + group_access.STARTUP_GRACE
        self.engine.health["ua"] = {"healthy": True, "group_quality": "checking"}
        self.run_at(self.day * 9)
        self.switch.assert_not_called()
        self.engine.health["ua"]["group_quality"] = "stable"
        self.run_at(self.day * 9 + 1)
        self.assertNotIn("group_exit_outages", self.engine.store.snapshot())
        self.switch.assert_not_called()

    def test_verified_exit_awaiting_probe_stays_safe_after_startup_window(self):
        self.add_exits(self.own)
        self.engine.health["ua"]["healthy"] = False
        self.run_at(0)
        after_deadline = self.day * 9
        self.engine.group_access_ready_at = self.now + after_deadline - 1
        self.engine.health["ua"] = {"healthy": True, "group_quality": "checking"}
        self.run_at(after_deadline)
        self.switch.assert_not_called()
        self.assertTrue(self.warning_at(after_deadline)["suspended"])
        self.engine.health["ua"]["group_quality"] = "unreachable"
        self.run_at(after_deadline + 1)
        self.switch.assert_called_once_with({"active": False})

    def test_failed_runtime_apply_keeps_durable_suspension_and_retries(self):
        self.run_at(0)
        self.switch.side_effect = OSError("syncconf")
        with self.assertRaises(OSError):
            self.run_at(self.day * 8)
        self.assertEqual(Store(self.store.path).snapshot()["limits"]["active"]["auto_off"], group_access.AUTO_OFF)
        self.assertIn("active", self.enabled())
        self.switch.side_effect = self.set_enabled
        self.run_at(self.day * 8 + 1)
        self.assertNotIn("active", self.enabled())

    def test_individual_limits_are_respected_during_pause_and_on_recovery(self):
        self.run_at(0)
        self.run_at(self.day * 8)
        self.store.mutate(lambda st: (
            st["limits"]["active"].update(expires=self.now + self.day * 8 + 1),
            st["limits"]["quota"].update(quota=3),
        ))
        limits.enforce(self.engine, self.now + self.day * 8 + 2)
        self.assertEqual(self.enabled(), {"system"})
        self.add_exits(self.own)
        self.run_at(self.day * 8 + 2)
        self.assertEqual(self.enabled(), {"system"})
        self.assertEqual(self.store.snapshot()["limits"]["active"]["auto_off"], "exp")
        limits.enforce(self.engine, self.now + self.day * 8 + 3)
        self.assertEqual(self.enabled(), {"quota", "system"})

    def test_group_recovery_does_not_clear_a_still_exhausted_monthly_quota(self):
        self.run_at(0)
        self.run_at(self.day * 8)
        now = self.now + self.day * 8 + 1
        key = month_key(now)
        self.store.mutate(lambda st: st["limits"]["quota"].update(period="month", auto_off="quota:2031-01"))
        self.engine.traffic.data["quota"]["months"] = {key: [2, 0]}
        with mock.patch("app.traffic.month_key", return_value=key):
            limits.enforce(self.engine, now)
            self.add_exits(self.own)
            self.run_at(self.day * 8 + 1)
            limits.enforce(self.engine, now)
            self.assertNotIn("quota", self.enabled())
            self.assertEqual(self.store.snapshot()["limits"]["quota"]["auto_off"], "quota:" + key)
            self.engine.traffic.data["quota"]["months"][key] = [0, 0]
            limits.enforce(self.engine, now + 1)
        self.assertIn("quota", self.enabled())

    def test_failed_immediate_limit_restore_leaves_a_retryable_marker(self):
        with (mock.patch.object(clients, "engine", self.engine), mock.patch.object(clients, "store", self.store),
              mock.patch.object(clients.time, "time", return_value=self.now),
              mock.patch.object(self.engine.srv, "update_client", side_effect=OSError("syncconf"))):
            with self.assertRaises(OSError):
                clients.apply_limits("quota", None, None, "total")
        self.assertEqual(self.store.snapshot()["limits"]["quota"]["auto_off"], "quota:total")
        limits.enforce(self.engine, self.now)
        self.assertIn("quota", self.enabled())

    def test_previous_owner_cannot_modify_a_reassigned_client(self):
        pk = "A" * 43 + "="
        self.store.mutate(lambda st: st["client_owners"].update({pk: "boris"}))
        self.engine.clients.append({"public_key": pk, "enabled": False})
        req = SimpleNamespace(account="anna", json=lambda: {"enabled": True})
        with (mock.patch.object(clients, "engine", self.engine), mock.patch.object(clients, "store", self.store),
              mock.patch.object(self.engine.srv, "update_client") as update,
              mock.patch.object(self.engine.srv, "delete_client") as delete):
            with self.assertRaises(HTTPError) as err:
                clients.edit_user(req, pk)
            self.assertEqual(err.exception.code, 403)
            with self.assertRaises(HTTPError) as err:
                clients.apply_limits(pk, None, None, "month", owner="anna")
            self.assertEqual(err.exception.code, 403)
            with self.assertRaises(HTTPError) as err:
                clients.del_user(req, pk)
            self.assertEqual(err.exception.code, 403)
            update.assert_not_called()
            delete.assert_not_called()

    def test_manual_disable_cancels_recovery_and_manual_enable_is_blocked(self):
        self.run_at(0)
        self.run_at(self.day * 8)
        with (mock.patch.object(clients, "engine", self.engine), mock.patch.object(clients, "store", self.store),
              mock.patch.object(clients.time, "time", return_value=self.now + self.day * 8),
              mock.patch.object(self.engine.srv, "update_client") as update):
            with self.assertRaises(HTTPError) as err:
                clients.set_client_enabled("active", True)
            self.assertEqual(err.exception.detail.key, "err.group_exit_suspended")
            update.assert_not_called()
            clients.set_client_enabled("active", False)
        self.add_exits(self.own)
        self.run_at(self.day * 8 + 1)
        self.assertEqual(self.enabled(), {"system"})

    def test_live_pause_survives_reassignment_and_restores_under_new_owner(self):
        self.run_at(0)
        self.run_at(self.day * 8)
        state_only = self.store.snapshot()
        state_only.pop("client_owners")
        state_only.pop("group_exit_outages")
        state_only["limits"] = {}
        state_only["groups"] = {"boris": {"clients": ["active"], "exits": []}}
        with mock.patch.object(backup, "engine", self.engine):
            self.store.mutate(lambda st: backup.restore_state(st, state_only, keep_live_group_pauses=True))
        self.assertEqual(self.store.snapshot()["limits"]["active"]["auto_off"], group_access.AUTO_OFF)
        self.run_at(self.day * 8 + 1)
        self.assertNotIn("active", self.enabled())
        self.add_exits({**self.own, "owner": "boris"})
        self.run_at(self.day * 8 + 2)
        self.assertEqual(self.enabled(), {"active", "system"})

    def test_known_auto_pause_is_released_when_client_becomes_ungrouped(self):
        self.run_at(0)
        self.run_at(self.day * 8)
        self.store.mutate(lambda st: (st.pop("panel_accounts"), st.pop("client_owners")))
        self.run_at(self.day * 8 + 1)
        self.assertEqual(self.enabled(), {"active", "system"})
        self.assertNotIn("active", self.store.snapshot()["limits"])
        self.assertNotIn("group_exit_outages", self.store.snapshot())

    def test_configured_duration_and_account_exception_round_trip_without_elapsed_timer(self):
        self.run_at(0)
        req = SimpleNamespace(json=lambda: {"group_exit_days": 3})
        with mock.patch.object(state, "engine", self.engine), mock.patch.object(state, "store", self.store):
            state.put_settings(req)
        self.assertEqual(self.warning_at(self.day)["deadline"], self.now + self.day * 4)
        self.run_at(self.day * 4)
        self.store.mutate(lambda st: st["panel_accounts"]["anna"].update(allow_no_exit=True))
        with mock.patch.object(backup, "engine", self.engine), mock.patch.object(backup, "store", self.store):
            saved = backup.make_backup()["state"]
        self.assertNotIn("group_exit_outages", saved)
        # Реальный публичный ключ AWG нужен валидатору копий.
        pk = "A" * 43 + "="
        saved["groups"]["anna"]["clients"] = [pk]
        saved["groups"]["boris"]["clients"] = []
        saved["limits"] = {pk: saved["limits"]["active"]}
        clean = backup.clean_backup_state(saved)
        with mock.patch.object(backup, "engine", self.engine):
            new = self.store.snapshot()
            backup.restore_state(new, clean)
        self.assertEqual(group_access.days(new), 3)
        self.assertTrue(group_access.exempt(new, "anna"))
        self.assertNotIn("group_exit_outages", new)
        self.assertEqual(new["limits"][pk]["auto_off"], group_access.AUTO_OFF)

        with mock.patch.object(backup, "engine", self.engine):
            live = {"settings": {}, "upstreams": [], "client_owners": {pk: "anna"}, "limits": {}}
            backup.restore_state(live, backup.clean_backup_state(saved), keep_live_group_pauses=True)
            self.assertIsNone(live["limits"][pk]["auto_off"])
            live["limits"][pk]["auto_off"] = group_access.AUTO_OFF
            saved["limits"][pk] = {"auto_off": None}
            backup.restore_state(live, backup.clean_backup_state(saved), keep_live_group_pauses=True)
            self.assertEqual(live["limits"][pk]["auto_off"], group_access.AUTO_OFF)

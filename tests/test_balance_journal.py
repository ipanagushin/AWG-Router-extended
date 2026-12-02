import csv
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
os.environ.setdefault("DRY_RUN", "1")
os.environ.setdefault("PANEL_PASSWORD", "test-password")

from app import balance_journal
from app.engine import Engine
from app.store import Store


class BalanceJournalTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.journal = balance_journal.BalanceJournal(str(self.directory / "journal"))
        self.now = 1_767_225_600

    def row(self, at, status="applied"):
        return {"at": at, "utc": balance_journal.utc_stamp(at), "scope": "group", "status": status, "group": "anna",
                "client": "peer", "client_name": "=formula()", "reason": "unavailable",
                "from": "a", "from_owner": "anna", "to": "b", "to_owner": "boris"}

    def test_retention_exports_and_daily_counts_survive_a_restart(self):
        self.journal.append([self.row(self.now - 30 * balance_journal.DAY)], self.now - 30 * balance_journal.DAY)
        self.journal.append([self.row(self.now, "failed"), self.row(self.now)], self.now)
        reloaded = balance_journal.BalanceJournal(str(self.journal.path))
        self.assertEqual(reloaded.summary("anna", self.now), {"to_pool": 1, "to_own": 0, "guests": 0})
        self.assertEqual(reloaded.summary("boris", self.now), {"to_pool": 0, "to_own": 0, "guests": 1})
        self.assertEqual(reloaded.exit_activity("boris"), ({"b": 1}, []))
        self.assertEqual([row["status"] for row in reloaded.exit_activity("anna")[1]], ["applied"])
        self.assertEqual(len(list(self.journal.path.glob("*.jsonl"))), 1)
        ndjson = reloaded.export(30, "jsonl", self.now).splitlines()
        self.assertEqual([json.loads(r)["status"] for r in ndjson], ["failed", "applied"])
        csv_rows = list(csv.DictReader(io.StringIO(reloaded.export(1, "csv", self.now).decode("utf-8-sig"))))
        self.assertEqual(csv_rows[-1]["client_name"], "'=formula()")

    def test_compaction_keeps_daily_counters_but_bounds_the_file(self):
        with mock.patch.object(balance_journal, "MAX_DAY_BYTES", 800):
            for i in range(10):
                self.journal.append([self.row(self.now + i)], self.now + i)
        path, = self.journal.path.glob("*.jsonl")
        self.assertLessEqual(path.stat().st_size, 800)
        reloaded = balance_journal.BalanceJournal(str(self.journal.path))
        self.assertEqual(reloaded.summary("anna", self.now + 10)["to_pool"], 10)
        self.assertEqual(reloaded.exit_activity("boris")[0], {"b": 10})
        self.assertLess(len(reloaded.export(1, "jsonl", self.now + 10).splitlines()), 10)

    def test_browser_day_includes_events_from_previous_utc_date(self):
        midnight = self.now + balance_journal.DAY
        local_midnight = midnight - 3 * 3600
        for at in (local_midnight - 60, local_midnight + 60, midnight + 60):
            self.journal.append([self.row(at)], at)
        now = midnight + 120
        self.assertEqual(self.journal.summary("anna", now)["to_pool"], 1)
        self.assertEqual(self.journal.summary("anna", now, since=local_midnight)["to_pool"], 2)
        self.assertEqual(self.journal.exit_activity("boris", since=local_midnight)[0], {"b": 2})
        self.assertEqual([row["at"] for row in self.journal.exit_activity("anna", since=local_midnight)[1]],
                         [midnight + 60, local_midnight + 60])

    def test_group_journal_keeps_its_own_recent_window(self):
        related = [self.row(self.now + i, status) for i, status in enumerate(("failed", "applied"))]
        self.journal.append(related, self.now + 1)
        other = [dict(self.row(self.now + i), group="dina", from_owner="dina", to_owner="ivan")
                 for i in range(2, 20)]
        self.journal.append(other, self.now + 19)
        reloaded = balance_journal.BalanceJournal(str(self.journal.path))
        self.assertEqual(reloaded.summary(None, self.now + 19)["recent"], other[-12:][::-1])
        self.assertEqual(reloaded.recent_for("anna"), related[::-1])
        self.assertEqual(reloaded.recent_for("boris"), related[::-1])
        self.assertEqual(reloaded.recent_for("dina"), other[-12:][::-1])
        self.assertEqual(reloaded.recent_for("unknown"), [])

    def test_history_pages_only_visible_rows_within_snapshot(self):
        at = self.now - balance_journal.DAY
        self.journal.append([self.row(at - 7 * balance_journal.DAY)], at - 7 * balance_journal.DAY)
        first = dict(self.row(at), client="first")
        self.journal.append([first], at)
        second, third = (dict(self.row(self.now), client=client) for client in ("second", "third"))
        unrelated = dict(second, group="other")
        self.journal.append([second, unrelated, third], self.now)
        self.journal.append([self.row(self.now + 1)], self.now + 1)

        def project(row):
            return {"client": row["client"]} if row["group"] == "anna" else None

        self.assertEqual(self.journal.history(self.now, 7, 0, 2, project), [{"client": "third"}, {"client": "second"}])
        self.assertEqual(self.journal.history(self.now, 7, 2, 2, project), [{"client": "first"}])

    def test_applied_and_failed_outcomes_are_distinct(self):
        e = Engine(Store(str(self.directory / "state.json")))
        e.clients = [{"public_key": "peer", "name": "Laptop"}]
        e.group_balance_owners = {"peer": "anna"}
        e._group_applied = {"peer": "a"}
        e.group_bal = {"peer": "b"}
        e.group_balancer.decisions = {"peer": {"from": "a", "to": "b", "reason": "sustained_load"}}
        st = {"upstreams": [{"id": "a", "name": "Home", "owner": "anna"},
                            {"id": "b", "name": "Pool", "owner": "boris"}], "routing": {}}
        with self.assertRaises(RuntimeError), e._group_apply_attempt():
            e._prepare_group_balance(st)
            raise RuntimeError("rule install failed")
        with self.assertRaises(RuntimeError), e._group_apply_attempt():
            e._prepare_group_balance(st)
            raise RuntimeError("rule install failed")
        self.assertEqual(e.balance_journal.summary("anna")["to_pool"], 0)
        self.assertEqual(e._group_applied["peer"], "a")
        e._prepare_group_balance(st)
        e._finish_group_balance("applied")
        report = e.balance_journal.summary(None)["recent"]
        self.assertEqual([row["status"] for row in report], ["applied", "failed"])
        self.assertEqual(report[0]["decided_at"], report[1]["decided_at"])
        self.assertEqual(e.balance_journal.summary("anna")["to_pool"], 1)

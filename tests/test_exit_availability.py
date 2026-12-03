import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app.exit_availability import STEP, ExitAvailability, probe_signals


class ExitAvailabilityTest(unittest.TestCase):
    def test_persistent_rollups_keep_only_measured_signals_and_respect_ownership(self):
        start = 1_767_225_600
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "availability.sqlite")
            store = ExitAvailability(path)
            store.record([
                (start, "exit", "alice", (1, 1, 1, 1)),
                (start + 32, "exit", "alice", (0, 0, 0, 2)),
                (start + STEP, "exit", "alice", (3, 0, 0, 0)),
                (start + 2 * STEP, "exit", "bob", (1, 3, 1, 1)),
            ], start + 3 * STEP)
            store.record([], start + STEP, node_hold=True)
            restored = ExitAvailability(path)
            restored.record([(start, "exit", "alice", (1, 1, 1, 1))], start + 3 * STEP)
            local = restored.view("exit", "alice", "hour", start + 3 * STEP)
            self.assertEqual(local["cells"][-4:], [[1, 1, 1, 2], [3, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]])
            self.assertEqual([interval["overall"] for interval in local["intervals"][-4:]],
                             [[0, 0, 1, 0], [0, 0, 0, 1], [1, 0, 0, 0], [1, 0, 0, 0]])
            self.assertEqual([interval["node_hold"] for interval in local["intervals"][-4:]],
                             [False, True, False, False])
            system = restored.view("exit", None, "day", start + 3 * STEP)
            self.assertEqual(system["cells"][-1], [3, 3, 1, 2])
            self.assertEqual(system["cells"][-2], [0, 0, 0, 0])
            self.assertEqual(system["intervals"][-1], {
                "overall": [1, 0, 2, 1],
                "signals": [[1, 2, 0, 1], [2, 1, 0, 1], [2, 2, 0, 0], [2, 1, 1, 0]], "node_hold": True,
            })
            self.assertEqual(system["intervals"][-2]["overall"], [24, 0, 0, 0])

    def test_icmp_without_reply_warns_only_after_a_previous_response(self):
        start = 1_767_225_600
        silent = {"endpoint": [0, 4], "tls": [2, 2]}
        baseline = {**silent, "endpoint_loss_pct": 100}
        with tempfile.TemporaryDirectory() as directory:
            store = ExitAvailability(str(Path(directory) / "availability.sqlite"))
            store.record([(start, "exit", None, probe_signals(silent, False)),
                          (start + STEP, "exit", None, probe_signals(baseline, False)),
                          (start + 2 * STEP, "exit", None, (1, 0, 0, 0)),
                          (start + 3 * STEP, "exit", None, (1, 1, 3, 1))], start + 3 * STEP)
            intervals = store.view("exit", None, "hour", start + 3 * STEP)["intervals"]
            self.assertEqual([slot["overall"] for slot in intervals[-4:]],
                             [[0, 1, 0, 0], [0, 0, 1, 0], [1, 0, 0, 0], [0, 0, 1, 0]])
            self.assertEqual([slot["signals"][1] for slot in intervals[-4:-2]],
                             [[1, 0, 0, 0], [0, 0, 0, 1]])

    def test_protocol_outcomes_are_independent(self):
        self.assertEqual(probe_signals({"endpoint": [0, 4], "tls": [2, 2], "udp": [[2, 3], None]}, False),
                         (0, 0, 1, 2))
        self.assertEqual(probe_signals({"endpoint": [1, 4], "tls": [0, 2]}, False), (0, 2, 3, 0))
        self.assertEqual(probe_signals({"tls": [2, 2], "udp": [[0, 3], [0, 3]]}, True), (0, 0, 2, 3))

    def test_separate_tls_and_udp_failures_do_not_become_a_single_outage(self):
        start = 1_767_225_600
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "availability.sqlite")
            store = ExitAvailability(path)
            store.record([(start, "exit", None, (1, 0, 3, 1))], start)
            restored = ExitAvailability(path)
            restored.record([(start + 30, "exit", None, (1, 0, 1, 3))], start + 30)
            hour = restored.view("exit", None, "hour", start + 30)
            self.assertEqual(hour["until"], start + 30)
            self.assertEqual(hour["cells"][-1], [1, 0, 3, 3])
            self.assertEqual(hour["intervals"][-1]["overall"], [0, 0, 1, 0])
            restored.record([(start + 60, "exit", None, (1, 0, 3, 3))], start + 60)
            reloaded = ExitAvailability(path)
            self.assertEqual(reloaded.view("exit", None, "hour", start + 61)["intervals"][-1]["overall"],
                             [0, 0, 0, 1])

    def test_legacy_history_is_readable_alongside_new_samples(self):
        start = 1_767_225_600
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "availability.sqlite")
            store = ExitAvailability(path)
            store.record([(start, "exit", None, (1, 0, 3, 3))], start)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("DROP TABLE slot_overall")
                db.execute("DROP TABLE slot_samples")
            restored = ExitAvailability(path)
            self.assertEqual(restored.view("exit", None, "hour", start)["intervals"][-1]["overall"], [0, 0, 0, 1])
            restored.record([(start + 30, "exit", None, (1, 0, 1, 1)),
                             (start + STEP, "exit", None, (1, 0, 1, 1))], start + STEP)
            actual = restored.view("exit", None, "hour", start + STEP)
            self.assertEqual([slot["overall"] for slot in actual["intervals"][-2:]], [[0, 0, 0, 1], [0, 1, 0, 0]])
            self.assertNotIn("sample", actual["intervals"][-2])

    def test_system_rollup_includes_legacy_outcomes_after_owner_change_in_same_slot(self):
        start = 1_767_225_600
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "availability.sqlite")
            store = ExitAvailability(path)
            store.record([(start, "exit", "alice", (3, 0, 0, 0)),
                          (start + 30, "exit", "bob", (1, 0, 1, 1))], start + 30)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("DELETE FROM slot_overall WHERE owner = 'alice'")
            local = store.view("exit", "bob", "hour", start + 31)
            system = store.view("exit", None, "hour", start + 31)
            self.assertEqual(local["intervals"][-1]["overall"], [0, 1, 0, 0])
            self.assertEqual(system["intervals"][-1]["overall"], [0, 0, 0, 1])

    def test_latest_details_survive_restart_and_respect_interval_and_owner(self):
        start = 1_767_225_600
        earlier = {"probe": {"at": start + 5, "tls": [0, 2], "latency_ms": None}}
        recovered = {"probe": {"at": start + 30, "tls": [2, 2], "latency_ms": 42}}
        other = {"probe": {"at": start + STEP + 10, "tls": [2, 2], "latency_ms": 99}}
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "availability.sqlite")
            store = ExitAvailability(path)
            store.record([
                (start + 5, "exit", "alice", (1, 0, 3, 3)),
                (start + 30, "exit", "alice", (1, 0, 1, 1)),
                (start + STEP + 10, "exit", "bob", (1, 0, 1, 1)),
            ], start + 2 * STEP, samples=[
                (start + 5, "exit", "alice", earlier),
                (start + 30, "exit", "alice", recovered),
                (start + STEP + 10, "exit", "bob", other),
            ])

            restored = ExitAvailability(path)
            restored.record([], start + 2 * STEP, samples=[(start + 5, "exit", "alice", earlier)])
            hour = restored.view("exit", "alice", "hour", start + STEP)
            self.assertEqual(hour["intervals"][-2]["sample"], recovered)
            self.assertEqual(hour["intervals"][-2]["overall"], [0, 0, 0, 1])
            self.assertNotIn("sample", hour["intervals"][-1])

            for owner, expected in (("alice", recovered), ("bob", other), (None, other)):
                with self.subTest(owner=owner):
                    day = restored.view("exit", owner, "day", start + 2 * STEP)
                    self.assertEqual(day["intervals"][-1]["sample"], expected)
            before_other_probe = restored.view("exit", None, "day", start + STEP)
            self.assertEqual(before_other_probe["intervals"][-1]["sample"], recovered)

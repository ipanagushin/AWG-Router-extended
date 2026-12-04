import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app.exit_availability import STEP, ExitAvailability, probe_signals


class ExitAvailabilityTest(unittest.TestCase):
    def test_details_show_ordered_changes_gaps_and_legacy_results_after_restart(self):
        start = 1_767_225_600
        healthy = {"probe": {"tls": [2, 2], "latency_ms": 19}}
        lossy = {"probe": {"tls": [2, 2], "udp": [[2, 3]], "latency_ms": 24}}
        down = {"probe": {"tls": [0, 2], "udp": [[0, 3]]}}
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "availability.sqlite")
            store = ExitAvailability(path)
            store.record([
                (start + 2 * STEP, "exit", "alice", (3, 0, 0, 0)),
                (start + 3600, "exit", "alice", (3, 0, 0, 0)),
            ], start + 3605, samples=[
                (start + 10, "exit", "alice", healthy),
                (start + 40, "exit", "alice", lossy),
                (start + 70, "exit", "alice", {"probe": {"tls": [2, 2], "latency_ms": 42}}),
                (start + 80, "exit", "bob", down),
                (start + 3600, "exit", "alice", down),
            ])

            restored = ExitAvailability(path)
            entries = restored.interval_details("exit", "alice", start, 3600, start + 3605)
            self.assertEqual([(r["at"] - start, r["state"]) for r in entries[:5]],
                             [(10, 1), (40, 2), (70, 1), (150, 0), (300, 3)])
            self.assertEqual(entries[0]["latency_ms"], 19)
            self.assertEqual(entries[1]["signals"], (0, 0, 1, 2))
            self.assertEqual(entries[1]["sample"], lossy)
            self.assertEqual(entries[2]["latency_ms"], 42)
            self.assertTrue(entries[4]["summary"])
            self.assertNotIn("sample", entries[4])
            self.assertNotIn(start + 3600, [r["at"] for r in entries])
            bob = restored.interval_details("exit", "bob", start, STEP, start + 85)[0]
            self.assertEqual((bob["state"], bob["sample"]), (3, down))
            self.assertEqual(restored.interval_details("exit", "alice", start + STEP, STEP, start + STEP + 10),
                             [{"at": start + STEP, "until": start + STEP + 10, "state": 0}])

    def test_old_healthy_round_only_uses_latency_from_its_own_snapshot(self):
        start = 1_767_225_600
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "availability.sqlite")
            store = ExitAvailability(path)
            store.record([], start + 40, samples=[
                (start + 10, "exit", None, {"probe": {"tls": [2, 2], "latency_ms": 19}}),
                (start + 40, "exit", None, {"probe": {"tls": [2, 2], "latency_ms": 42}}),
            ])
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("UPDATE probe_rounds SET payload = NULL")

            older, latest = store.interval_details("exit", None, start, STEP, start + 40)
            self.assertNotIn("latency_ms", older)
            self.assertEqual(latest["latency_ms"], 42)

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
                "aggregated": [0, 2, 1],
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
                db.execute("DROP TABLE probe_rounds")
            restored = ExitAvailability(path)
            self.assertEqual(restored.view("exit", None, "hour", start)["intervals"][-1]["overall"], [0, 0, 0, 1])
            self.assertEqual(restored.interval_details("exit", None, start, STEP, start + STEP),
                             [{"at": start, "until": start + STEP, "state": 3,
                               "signals": [1, 0, 3, 3], "summary": True}])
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

    def test_round_counts_keep_minority_warn_and_preserve_legacy_and_owner_scope(self):
        start = 1_767_225_600
        warning = {"probe": {"at": start + 35, "tls": [2, 2], "udp": [[2, 3]], "latency_ms": 47}}
        healthy = [{"probe": {"at": start + 60 + i * 30, "tls": [2, 2]}} for i in range(19)]
        failure = {"probe": {"at": start + 55, "tls": [0, 2]}}
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "availability.sqlite")
            store = ExitAvailability(path)
            store.record([(start + 2 * STEP, "exit", "alice", (3, 0, 0, 0)),
                          (start - STEP, "exit", "alice", (1, 0, 1, 0))], start + 620)
            rounds = [(sample["probe"]["at"], "exit", "alice", sample) for sample in healthy]
            rounds.append((start + 35, "exit", "alice", warning))
            store.record([], start + 620, samples=[*rounds, (start + 55, "exit", "bob", failure)])
            store = ExitAvailability(path)
            store.record([], start + 625, samples=rounds)

            day = store.view("exit", "alice", "day", start + 625)["intervals"]
            self.assertEqual(day[-1]["checks"], [19, 1, 0])
            self.assertEqual(day[-1]["aggregated"], [0, 0, 1])
            self.assertEqual(day[-1]["example"], warning)
            self.assertEqual(day[-1]["sample"], healthy[-1])
            self.assertNotIn("checks", day[-2])
            self.assertEqual(day[-2]["aggregated"], [1, 0, 0])
            system = store.view("exit", None, "day", start + 625)["intervals"][-1]
            self.assertEqual(system["checks"], [19, 1, 1])
            self.assertEqual(system["example"], failure)

            hour = store.view("exit", "alice", "hour", start + 625)["intervals"]
            self.assertEqual(hour[-5]["checks"], [3, 1, 0])
            waiting = store.view("exit", "alice", "hour", start + 775)["intervals"][-1]
            self.assertNotIn("checks", waiting)
            self.assertNotIn("aggregated", waiting)
            preview = store.last_hour(["exit", "other"], "alice", start + 625)
            self.assertEqual(preview["until"] - preview["start"], 3600)
            self.assertEqual(preview["step"], 600)
            intervals = preview["exits"]["exit"]
            self.assertEqual(intervals[-2]["aggregated"], [1, 0, 0])
            self.assertEqual(intervals[-1], {"checks": [19, 1, 0], "aggregated": [0, 0, 1]})
            self.assertEqual(preview["exits"]["other"], [{} for _ in range(6)])
            # An hour starts mid-slot. The probe exactly an hour old still counts.
            boundary = start + 60 + 3600
            self.assertEqual(store.last_hour(["exit"], "alice", boundary)["exits"]["exit"][0]["checks"], [19, 0, 0])
            self.assertEqual(store.last_hour(["exit"], "alice", boundary + 0.1)["exits"]["exit"][0]["checks"], [18, 0, 0])
            # Checks on either side of a preview boundary can share the same fine slot.
            split = store.last_hour(["exit"], "alice", start + 665)["exits"]["exit"]
            self.assertEqual(split[-2]["checks"], [1, 1, 0])
            self.assertEqual(split[-1]["checks"], [18, 0, 0])

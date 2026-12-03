import tempfile
import unittest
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

    def test_icmp_without_reply_is_a_warning_when_tls_succeeds(self):
        start = 1_767_225_600
        with tempfile.TemporaryDirectory() as directory:
            store = ExitAvailability(str(Path(directory) / "availability.sqlite"))
            store.record([(start, "exit", None, (1, 3, 1, 0)),
                          (start + STEP, "exit", None, (1, 0, 0, 0)),
                          (start + 2 * STEP, "exit", None, (1, 1, 3, 1))], start + 2 * STEP)
            intervals = store.view("exit", None, "hour", start + 2 * STEP)["intervals"]
            self.assertEqual([slot["overall"] for slot in intervals[-3:]],
                             [[0, 0, 1, 0], [1, 0, 0, 0], [0, 0, 1, 0]])

    def test_protocol_outcomes_are_independent(self):
        self.assertEqual(probe_signals({"endpoint": [0, 4], "tls": [2, 2], "udp": [[2, 3], None]}, False),
                         (0, 3, 1, 2))
        self.assertEqual(probe_signals({"tls": [2, 2], "udp": [[0, 3], [0, 3]]}, True), (0, 0, 2, 3))

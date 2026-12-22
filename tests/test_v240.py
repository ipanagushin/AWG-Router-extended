import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from app import balance, nftgen, probe
from app.engine.common import UpRT
from app.engine.probe_worker import ProbeWorker
from app.engine.quality import LatencyProfile, load_condition, traffic_band, udp_silent
from app.engine.tunnels import TunnelsMixin
from app.exit_availability import ExitAvailability, STEP
from app.traffic import Traffic


class QualityTest(unittest.TestCase):
    def test_tls_window_excludes_udp_and_icmp(self):
        order = []
        def capture(name, value):
            def run(*args, **kwargs):
                order.append(name)
                return value
            return run

        for name, result in [("_counters", (0, None, None)), ("answer_ms", 45),
                             ("quic_sample", [1, 3]), ("endpoint_sample", [1, 4])]:
            self.enterContext(mock.patch.object(probe, name, side_effect=capture(name, result)))
        self.enterContext(mock.patch.object(probe.time, "time", side_effect=capture("time", 123)))
        sample = probe.path_sample("192.0.2.1", True, (1, "awgr1"))
        self.assertEqual(order, ["_counters", "answer_ms", "answer_ms", "_counters", "time",
                                 "quic_sample", "quic_sample", "endpoint_sample"])
        self.assertEqual(sample["observed"], 123)

    def test_short_checks_require_matching_traffic_at_measurement_time(self):
        stats = balance.Balancer()
        stats.feed({}, 10)
        stats.feed({("a", "client"): [0, 750_000], ("b", "client"): [750_000, 0]}, 20)
        stats.feed({}, 30)
        sample = {"_load": {"rx_mbps": 1.2, "duration_ms": 70}}
        for uid, at, expected in (("a", 9, None), ("a", 20, "loaded"), ("a", 21, None), ("b", 15, None)):
            sample["_client_mbps"] = stats.measured_mbps(uid, at)
            self.assertEqual(load_condition(sample, (1, None)), expected)
        sample["_load"]["tx_mbps"] = 0
        self.assertEqual(traffic_band(sample, (1, 1)), 0)
        sample["_load"].update(rx_mbps=1, duration_ms=400)
        self.assertEqual(load_condition(sample, (1, None)), "loaded")
        self.assertIsNone(load_condition(sample, (None, 1)))
        stats.feed({}, 5)
        self.assertEqual(stats.measured_mbps("a", 15), (0, 0))

    def test_inflight_limit_changes_clock_errors_and_partial_replies(self):
        r = UpRT(1, "config", "node")
        r.probe_caps = (100, None)
        result = dict(tls=[2, 2], udp=None, endpoint=None, observed=90, latency_ms=50,
                      load={"rx_mbps": 50, "tx_mbps": 1, "duration_ms": 200})
        with mock.patch("app.engine.tunnels.time.time", return_value=100):
            for change in ({"observed": 84}, {"observed": 101}, {"observed": float("nan")},
                           {"latency_ms": None}, {"tls": [0, 2]}, {"latency_ms": -1}):
                TunnelsMixin._record_probe(r, "host", "owner", False, result | change)
            self.assertFalse(r.group_probes)
            TunnelsMixin._record_probe(r, "host", "owner", False, result)
        sample, = r.group_probes
        self.assertEqual(sample["at"], 90)
        self.assertEqual(r.latency_profile.observe(sample, {"rate_down": 50}, 500, False), {})
        def check(**kwargs):
            return r.latency_profile.observe(sample | kwargs, {"rate_down": 100}, 500, False)
        for i in range(8):
            check(at=100+i)
        self.assertTrue(check(at=108, latency_ms=240)["slow"])
        self.assertFalse(check(at=109, latency_ms=240, tls=[1, 2])["slow"])
        self.assertIsNone(check(at=110, latency_ms=300, _load=dict(result["load"], cpu=90))["baseline_ms"])
        self.assertEqual(check(at=111)["baseline_ms"], 50)

    def test_one_way_capacity_and_current_delay_bound_prediction(self):
        src = {"id": "a", "quality": "slow", "latency_ms": 300, "up": 100, "down": 100}
        dst = dict(src, id="b", quality="stable", latency_ms=50, down=10, up=None)
        self.assertFalse(balance.improves_delay(src, dst, [0, 1_100_000], .85))
        self.assertTrue(balance.improves_delay(src, dst, [5_000_000, 0], .85))
        dst.update(up=10, latency_ms=295, profile={0: 25})
        stats = balance.Balancer()
        stats.assign = {"client": "a"}
        stats.client_rate = {("client", "a"): [0, 180_000]}
        stats.exit_rate = {"a": [0, 1_000_000]}
        for at in (0, 200, 400):
            self.assertEqual(stats.plan([src, dst], ["client"], at), {"client": "a"})
        dst["latency_ms"] = 100
        dst["pending_probe"] = True
        self.assertEqual(stats.plan([src, dst], ["client"], 410), {"client": "a"})
        dst["pending_probe"] = False
        self.assertEqual(stats.plan([src, dst], ["client"], 420), {"client": "b"})

    def test_only_confirmed_load_and_comparable_samples(self):
        profile = LatencyProfile()
        caps = {"rate_down": 100, "rate_up": 50}

        def check(at, ms=50, cpu=12, rx=10, tx=1, owner="a", hold=False, settings=caps):
            sample = {"at": at, "_owner": owner, "_endpoint": "1", "tls": [2, 2], "latency_ms": ms,
                      "_load": {"rx_mbps": rx, "tx_mbps": tx, "cpu": cpu}}
            return profile.observe(sample, settings, 500, hold)

        for _ in range(20):
            self.assertIsNone(check(0)["baseline_ms"])
        for n in range(1, 8):
            check(30 * n)
        self.assertEqual(profile.prediction(230), {0: 50})
        self.assertTrue(check(240, 260)["slow"])
        self.assertFalse(check(270, 260, rx=55)["slow"])
        self.assertEqual(check(300, 260, tx=43)["condition"], "loaded")
        self.assertTrue(check(330, 800, tx=49)["slow"])
        self.assertEqual(check(360, 90, 92)["condition"], "node_loaded")
        self.assertIsNone(check(390, owner="b")["baseline_ms"])
        self.assertIsNone(check(420, rx=800, settings={})["condition"])
        self.assertEqual(check(450, hold=True), {})
        self.assertFalse(profile.prediction(5000))

    def test_udp_requires_two_complete_silent_rounds(self):
        silent = {"at": 1, "udp": [[0, 3], [0, 3]]}
        for pairs in (None, [None, [0, 3]], [[0, 3], [1, 3]]):
            self.assertFalse(udp_silent([silent, {"at": 31, "udp": pairs}]))
        self.assertFalse(udp_silent([silent, silent]))
        self.assertFalse(udp_silent([silent, dict(silent, at=300)]))
        self.assertTrue(udp_silent([silent, dict(silent, at=31)]))

    def test_projected_latency_and_capacity(self):
        pool = balance.GroupBalancer()
        stats = balance.Balancer()
        pool.assign = {"client": "slow"}
        stats.client_rate = {("client", "slow"): [0, 7_000_000]}
        source = dict(id="slow", quality="slow", latency_ms=300, owner="a", quota_used=0, up=100, down=100)
        dest = dict(source, id="other", quality="stable", latency_ms=50, profile={2: 280})

        def plan():
            return pool.plan([source, dest], {"client": "a"}, stats, .85, 1000)["client"]

        self.assertEqual(plan(), "slow")
        source["owner"] = "borrowed"
        self.assertEqual(plan(), "slow")
        dest["profile"][2] = 100
        stats.exit_rate["other"] = [0, 5_000_000]
        self.assertEqual(plan(), "slow")
        stats.exit_rate.clear()
        self.assertEqual(plan(), "other")

    def test_interface_counter_delta_and_reset(self):
        load = probe._load((1, None, (1, 2, 1, 1, 4, 4, 3, 5)), (2, None, (1, 2, 1, 1, 0, 7, 4, 5)))
        self.assertNotIn("rx_drops", load)
        self.assertEqual((load["tx_drops"], load["rx_errors"]), (3, 1))


class StorageTest(unittest.TestCase):
    def store(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        store = ExitAvailability(Path(root) / "checks.db", buffered=True)
        self.addCleanup(store.close)
        return store

    def test_existing_database_upgrades_once_and_low_space_keeps_old_layout(self):
        for space in (0, 10**9):
            with self.subTest(space=space):
                store = self.store()
                with closing(sqlite3.connect(store.path)) as db, db:
                    db.executescript("""
                        CREATE TABLE slots (stamp INTEGER, exit TEXT, owner TEXT, transport INTEGER,
                            icmp INTEGER, tls INTEGER, udp INTEGER, PRIMARY KEY(exit,stamp,owner)) WITHOUT ROWID;
                        CREATE TABLE probe_rounds (exit TEXT, observed REAL, owner TEXT, stamp INTEGER,
                            state INTEGER, payload TEXT, PRIMARY KEY(exit,observed,owner)) WITHOUT ROWID;
                        CREATE INDEX probe_rounds_by_owner ON probe_rounds (owner, observed);
                        INSERT INTO slots VALUES (1500, 'a', 'alice', 1, 0, 1, 0);
                        INSERT INTO probe_rounds VALUES ('a', 1505, 'alice', 1500, 1, '{"probe":{"latency_ms":34}}');
                        INSERT INTO probe_rounds VALUES ('a', 1505, 'bob', 1500, 3, '{"probe":{"tls":[0,2]}}');
                    """)
                with mock.patch("app.exit_availability.shutil.disk_usage", return_value=SimpleNamespace(free=space)):
                    store.record([(1530, "a", "alice", (1, 0, 1, 0, 1))], 1530,
                                 samples=[(1530, "a", "alice", {"probe": {"latency_ms": 90}}, 1)])
                store.close()
                with closing(sqlite3.connect(store.path)) as db:
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                    key, = [r[1] for r in db.execute("PRAGMA table_info(probe_rounds)") if r[5] == 1]
                    self.assertEqual(key, "stamp" if space else "exit")
                history = store.interval_details("a", "alice", 1500, STEP, 1550)
                self.assertEqual([x["latency_ms"] for x in history], [34, 90])
                self.assertEqual(store.view("a", "alice", "hour", 1550)["intervals"][-1]["checks"], [2, 0, 0])
                self.assertEqual(store.last_hour(["a"], "bob", 1550)["exits"]["a"][-1]["checks"], [0, 0, 1])

    def test_reader_lock_and_invalid_sample_do_not_destroy_pending_batch(self):
        store = self.store()
        def record(at, ms=50):
            store.record([], at, samples=[(at, "x", "alice", {"probe": {"latency_ms": ms}}, 1)])
        record(1500)
        with closing(sqlite3.connect(store.path)) as db:
            db.execute("BEGIN")
            db.execute("SELECT * FROM probe_rounds").fetchall()
            record(1530)
            with self.assertLogs("awgr.exit_availability", level="WARNING") as logs:
                record(1540, float("nan"))
                record(1550, float("inf"))
            self.assertEqual(len(logs.records), 1)
            record(1680)
            self.assertTrue(store.db.in_transaction)
        store.record([], 1690)
        self.assertFalse(store.db.in_transaction)
        with closing(sqlite3.connect(store.path)) as db:
            self.assertEqual(db.execute("SELECT observed FROM probe_rounds ORDER BY observed").fetchall(),
                             [(1500,), (1530,), (1680,)])

    def test_background_writer_is_bounded_and_drains_latest_on_shutdown(self):
        store = self.store()
        store.start()
        start = int(time.time())
        entered = threading.Event()
        release = threading.Event()
        original = store._record

        def blocked(*args):
            entered.set()
            release.wait(timeout=5)
            original(*args)

        def record(i):
            at = start + i
            store.record([], at, samples=[(at, "x", "a", {"probe": {"latency_ms": i}}, 1)])

        with mock.patch.object(store, "_record", side_effect=blocked), self.assertLogs("awgr.exit_availability"):
            try:
                record(0)
                self.assertTrue(entered.wait(2))
                for n in range(1, 21):
                    record(n)
                self.assertEqual(len(store.pending), 8)
                self.assertEqual(store.skipped, 12)
            finally:
                release.set()
                store.close()
        self.assertFalse(store.worker.is_alive())
        with closing(sqlite3.connect(store.path)) as db:
            self.assertEqual([row[0] - start for row in db.execute("SELECT observed FROM probe_rounds ORDER BY observed")],
                             [0, *range(13, 21)])

    def test_abrupt_exit_keeps_the_last_commit_and_allows_resume(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(root) / "crash.sqlite"
        subprocess.run([sys.executable, "-B", "-c", """
import os, sys
from app.exit_availability import ExitAvailability
store = ExitAvailability(sys.argv[1], buffered=True)
for at in [1500, 1530, 1560]:
    store.record([(at, "x", "a", (0, 0, 1, 1, 1))], at,
                 samples=[(at, "x", "a", {"probe": {"tls": [2, 2], "latency_ms": 50}}, 1)])
os._exit(0)
""", str(path)], check=True, timeout=10)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("SELECT observed FROM probe_rounds").fetchall(), [(1500,)])
        store = ExitAvailability(path, buffered=True)
        self.addCleanup(store.close)
        for at in [1500, 1590]:
            store.record([], 1590, samples=[(at, "x", "a", {"probe": {"latency_ms": 80}}, 1)])
        self.assertEqual([r["at"] for r in store.interval_details("x", "a", 1500, STEP, 1590)], [1500, 1590])

    def test_neutral_rounds_survive_concurrent_views_without_changing_availability(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        store = ExitAvailability(Path(root) / "checks.db", buffered=True)
        self.addCleanup(store.close)
        def record(at):
            sample = {"probe": {"tls": [0, 2]}, "condition": "checking"}
            store.record([(at, "x", "a", (1, 0, 3, 0, 0))], at,
                         samples=[(at, "x", "a", sample, 0), (at, "x", "b", {"probe": {"tls": [2, 2]}}, 1)])
        def read(_):
            interval = store.view("x", "a", "hour", 1649)["intervals"][-1]
            self.assertNotIn("checks", interval)
            self.assertEqual(interval["overall"], [1, 0, 0, 0])
            self.assertEqual(store.last_hour(["x"], "a", 1649)["exits"]["x"][-1], {})
        record(1500)
        with ThreadPoolExecutor(4) as threads:
            tasks = [threads.submit(fn, i) for i in range(1501, 1520) for fn in (read, record)]
            for future in tasks:
                future.result(timeout=5)
        entries = store.interval_details("x", "a", 1500, STEP, 1649)
        self.assertEqual(len(entries), 20)
        self.assertTrue(all(not row["state"] and row["signals"][2] == 3 for row in entries))

    def test_speed_history_batches_cross_hours_flush_and_restore(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        tr = Traffic(str(Path(root) / "traffic.json"))
        start = 1_767_225_600 + 3540
        def sample(n):
            peer = {"public_key": "client", "enabled": True, "live": {"tx": n * 300, "rx": n * 600}}
            tr.sample_speed([peer], "server", {}, now=start + n * 30, monotonic=n * 30)

        for i in range(5):
            sample(i)
        self.assertFalse(tr._speed_dir.exists())
        self.assertEqual(len(tr.speed_chart(None, start + 120)["points"]), 4)
        sample(5)
        self.assertEqual(len(list(tr._speed_dir.glob("*.jsonl"))), 2)
        sample(6)
        tr.save(flush_speed=False)
        self.assertTrue(tr._speed_pending)
        tr.save()
        with mock.patch("app.traffic.time.time", return_value=start + 180):
            restarted = Traffic(tr.path)
            self.assertEqual(restarted.speed_chart(None, start + 180), tr.speed_chart(None, start + 180))
            sample(7)
            tr.replace({})
            self.assertFalse(tr._speed_pending)
            self.assertFalse(Traffic(tr.path).speed_chart(None, start + 210)["points"])

    def test_pending_checks_live_without_read_flush_and_shutdown_commits(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checks.db"
            store = ExitAvailability(path, buffered=True)
            start = 1_767_225_600
            def record(offset):
                at = start + offset
                sample = {"probe": {"tls": [2, 2], "udp": [[1, 3]], "latency_ms": 80}, "issues": ["udp"]}
                store.record([(at, "x", "a", (0, 0, 1, 2, 1))], at, samples=[(at, "x", "a", sample, 1)])

            record(0)
            with closing(sqlite3.connect(path)) as db:
                def count():
                    return db.execute("SELECT count(*) FROM probe_rounds").fetchone()[0]

                for offset in range(30, 151, 30):
                    record(offset)
                    self.assertEqual(count(), 1)
                live = store.interval_details("x", "a", start, STEP, start + 150)
                self.assertEqual([x["state"] for x in live], [1] * 5)
                self.assertEqual(live[-1]["signals"], (0, 0, 1, 2))
                self.assertEqual(count(), 1)
                record(180)
                self.assertEqual(count(), 6)
                store.close()
                self.assertEqual(count(), 7)


class RoutingTest(unittest.TestCase):
    def test_cache_scoped_to_eligible_flows_preserves_enforcement(self):
        policy = {"rules": [([str(i)], 1) for i in range(9)], "default": "block",
                  "slots": list(range(9)), "lims": [0] * 9, "domain": [(["a"], 1)]}
        args = ("awg0", {str(i): [f"11.1.{i}.0/24"] for i in range(9)},
                [{"num": 1, "allowed_ips": ["10.0.0.1"]}], policy, {})
        opts = dict(sniff_port=10443, labels=True, limits={0: (10000, 10000)}, quic=True)
        slow = nftgen.generate(*args, **opts)
        rules = nftgen.generate(*args, **opts, route_cache=True)
        self.assertNotIn("route_cache", slow)
        self.assertIn("ct state established ct direction original", rules)
        self.assertIn("ct mark 0 th dport != { 80, 443 }", rules)
        self.assertIn("size 32768", rules)
        self.assertLess(rules.index("ip daddr @local4 return"), rules.index("map @route_cache"))
        self.assertEqual(slow.split("chain c_forward")[1], rules.split("chain c_forward")[1])

    def test_worker_reuses_restarts_and_changes_namespace(self):
        worker = ProbeWorker()
        self.addCleanup(worker.close)
        target = SimpleNamespace(pid=os.getpid(), key="first")
        popen = subprocess.Popen
        # Run the real protocol without nsenter or network probes.
        def launch(argv, **kwargs):
            return popen([sys.executable, *argv[argv.index("python3") + 1:]], **kwargs)
        with mock.patch("app.engine.probe_worker.subprocess.Popen", side_effect=launch):
            job = {"jobs": [[0, "", "", False]], "spread": False}
            self.assertEqual(worker.request(target, job, 3), [None])
            first = worker.process
            worker.request(target, job, 3)
            self.assertIs(worker.process, first)
            first.kill()
            first.wait(timeout=3)
            self.assertEqual(worker.request(target, job, 3), [None])
            self.assertIsNot(worker.process, first)
            first = worker.process
            target.key = "second"
            worker.request(target, job, 3)
            self.assertIsNot(worker.process, first)
            self.assertIsNotNone(first.returncode)
            with self.assertRaises(TimeoutError):
                worker.request(target, job, 0)
            self.assertIsNone(worker.process)
            self.assertEqual(worker.request(target, job, 3), [None])

"""Forwarding invariants and the load context of scheduled checks."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from app import balance, nftgen, probe
from app.engine.common import UpRT
from app.engine.node_health import EXIT_OFFSET, NodeMonitor
from app.engine.tunnels import TunnelsMixin, _probe_load
from app.exit_availability import ExitAvailability, STEP


class LoadContextTest(unittest.TestCase):
    def test_measurement_excludes_steal_and_counts_each_direction(self):
        before = (1, (0,) * 8, (250, 300))
        after = (3, (20, 0, 10, 5, 5, 0, 50, 10), (25000250, 50000300))
        self.assertEqual(probe._load(before, after), dict(
            duration_ms=2000, cpu=80, softirq=50, steal=10, rx_mbps=100, tx_mbps=200))
        self.assertEqual(probe._load(before, (2, None, (1, 2))), {"duration_ms": 1000})
        self.assertEqual(probe._load(before, before), {})

    def test_configured_limits_only_and_unknown_cpu(self):
        load = {"cpu": 12, "rx_mbps": 85, "tx_mbps": 10}
        sample = {"_load": load}
        self.assertFalse(_probe_load(sample, {})["high"])
        self.assertTrue(_probe_load(sample, {"rate_down": 100})["high"])
        self.assertFalse(_probe_load(sample, {"rate_up": 100})["high"])
        self.assertTrue(_probe_load({"_load": {"cpu": 80}}, {})["high"])
        self.assertIsNone(_probe_load({"_load": {"rx_mbps": 500}}, {})["high"])
        self.assertIsNone(_probe_load({}, {}))

    def test_missed_replies_do_not_change_routing_or_cross_owners(self):
        rt = UpRT(1, "conf", "node")
        result = dict(tls=[2, 2], udp=[[3, 3], [2, 3]], endpoint=[4, 4], latency_ms=96,
                      endpoint_ms=11.2, load={"cpu": 100, "softirq": 62, "tx_mbps": 201})
        for owner, at, expected in (("a", 100, []), ("a", 131, ["udp"]), ("b", 162, []), ("b", 300, [])):
            with mock.patch("app.engine.tunnels.time.time", return_value=at):
                TunnelsMixin._record_probe(rt, "192.0.2.1", owner, True, result)
            sample = rt.group_probes[-1]
            self.assertEqual(sample["repeated"], expected)
            self.assertEqual(sample["endpoint_ms"], 11.2)
            self.assertTrue(_probe_load(sample, {})["high"])
            self.assertEqual(balance.group_quality(rt.group_probes, "stable", 500, 2), "stable")

    def test_direct_delay_checks_target_and_partial_recovery(self):
        m = NodeMonitor()
        m.key, m.running = "node", True
        t = mock.Mock(key="node")
        with mock.patch("app.engine.node_health.time.sleep", side_effect=lambda _: setattr(m, "key", "changed")) as wait:
            m._run(t, "node", EXIT_OFFSET)
        wait.assert_called_once_with(5)
        t.ns.assert_not_called()
        self.assertFalse(m.running)
        for now, pair, expected in ((10, [1, 2], False), (41, [1, 2], True), (72, [2, 2], False), (103, [1, 2], False)):
            m._publish({"tls": pair, "route_missing": False}, now)
            self.assertEqual(m._view([], now)["repeated"], expected)
            self.assertFalse(m.hold)

    def test_full_context_retained_for_healthy_rounds_and_restricted_to_admin(self):
        from app.api import state
        start = 1_767_225_600
        with tempfile.TemporaryDirectory() as tmp:
            store = ExitAvailability(str(Path(tmp) / "availability.sqlite"))
            rows = [(start + i, "id", None, {"probe": {"tls": [2, 2], "latency_ms": i},
                                             "load": {"cpu": i, "high": False}}) for i in (10, 40)]
            store.record([], start + 40, samples=rows)
            entries = store.interval_details("id", None, start, STEP, start + 60)
            self.assertEqual([e["sample"]["load"]["cpu"] for e in entries], [10, 40])
            entries[0]["example"] = {"load": {"cpu": 12}}
            state._hide_host_load(entries)
            self.assertNotIn("load", str(entries))
        e = SimpleNamespace(health={"id": {"path_probe": {"at": 50}}},
                            rt={"id": SimpleNamespace(probe_load=(50, {"cpu": 87}))},
                            target=SimpleNamespace(exists=True))
        with mock.patch.object(state, "engine", e):
            u = {"id": "id", "name": "Shared", "owner": None}
            self.assertEqual(state._quality_row(u, None)["load"], {"cpu": 87})
            self.assertNotIn("load", state._quality_row(u, "team"))
            e.rt["id"].probe_load = (40, {"cpu": 90})
            self.assertNotIn("load", state._quality_row(u, None))

    def test_syn_gate_keeps_forwarding_restrictions_and_per_interface_mtu(self):
        ups = [{"num": i, "mtu": 1280 + i, "allowed_ips": ["10.0.0.1"]} for i in range(1, 9)]
        rules = nftgen.generate("awg0", {"ru": ["5.0.0.0/8"]}, ups,
                                {"rules": [(["ru"], "direct")], "default": 1, "domain": [(["a"], 1)]},
                                {}, 10443, quic=True, dom_filter=True)
        fwd = rules.split("chain c_forward {")[1].split("}")[0]
        self.assertEqual(fwd.count("tcp flags"), 1)
        self.assertNotIn("maxseg", fwd)
        for i in range(1, 9):
            self.assertEqual(fwd.count(f"@exit_clients_{i} "), 2)
            self.assertIn(f'iifname "awgr{i}" tcp option maxseg size > {1240 + i}', rules)
            self.assertIn(f'oifname "awgr{i}" tcp option maxseg size > {1240 + i}', rules)
        self.assertIn("ip daddr @l_ru", rules)
        self.assertIn("tcp dport { 80, 443 } ip daddr @", nftgen.dom_ruleset("awg0"))

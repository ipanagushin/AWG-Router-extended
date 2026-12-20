"""Routing, accounting, host metrics and probe scheduling in 2.3.5."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import config, hostnet, nftgen, probe
from app.engine.common import UpRT
from app.engine.tunnels import PROBE_STALE, TunnelsMixin


class RoutingTest(unittest.TestCase):
    def test_merge_only_identical_memberships(self):
        data = {"a": ["5.0.0.0/8"], "b": ["5.0.0.0/8", "7.0.0.0/8"], "c": ["6.0.0.0/8"]}
        gp = {"default": "block", "rules": [(["a", "missing", "b", "c"], 1), (["c"], "direct")],
              "slots": [2, 4], "lims": [0, None]}
        cp = {"default": "direct", "rules": [(["c"], 1), (["b", "a"], "block")], "slots": [0, 3]}
        rules = nftgen.generate("awg0", data, [{"num": 1, "allowed_ips": ["10.0.0.1"]}],
                                gp, {"10.0.0.1": cp}, labels=True, limits={0: (100, 100)})
        self.assertEqual(rules.count("set union_"), 1)
        self.assertEqual(rules.count("5.0.0.0/8"), 1)
        self.assertIn("ip daddr @union_0 ct label set 2 ct label set 64 ct label set 127 goto o_u1", rules)
        self.assertIn("ip daddr @union_0 ct label set 3 goto o_block", rules)
        self.assertIn("ip daddr @l_c ct label set 4 goto o_direct", rules)
        self.assertIn("@exit_clients_1", rules)
        self.assertNotIn("@l_missing", rules)
        cp["rules"][1] = (["b"], "block")
        rules = nftgen.generate("awg0", data, [{"num": 1}], gp, {"10.0.0.1": cp}, labels=True)
        self.assertNotIn("union_", rules)
        self.assertIn("@l_a", rules)
        self.assertIn("@l_b", rules)

    def test_sparse_slots_and_linear_fallback(self):
        slots = [0, 2, 4, 5, 6, 8, 16, 30, 31, 32, 48, config.RULE_DEFAULT_SLOT]
        text = nftgen.racct_ruleset("awg0", reversed(slots))
        flat = nftgen.racct_ruleset("awg0", slots, grouped=False)
        self.assertNotIn("goto", flat)
        for side in ("up", "down"):
            self.assertIn(f"ct label 2,4,5,6,8,16,30,31 goto r_{side}_0", text)
            self.assertIn(f"ct label 32,48 goto r_{side}_1", text)
            self.assertEqual(text.count(f"update @{side}"), len(slots))
            self.assertEqual(flat.count(f"update @{side}"), len(slots))
            self.assertLess(text.index(f"r_{side} ct label 0 update"), text.index(f"goto r_{side}_rules"))
            self.assertGreater(text.index(f"r_{side} ct label 63 update"), text.index(f"goto r_{side}_rules"))

    def test_pause_resume_and_old_nft(self):
        target = mock.Mock(key="k", iface="awg0")
        e = TunnelsMixin()
        e.labels_on = lambda: True
        e.clients, e.racct_state, e.traffic = [], None, mock.Mock()
        e.rule_keys = mock.Mock()
        e.rule_slots = lambda st: [*range(48), config.RULE_DEFAULT_SLOT]
        global_rule, own_rule = {}, {"rate_down": 1}
        st = {"settings": {"light_stats": True}, "routing": {"rules": [global_rule]},
              "clients": {"c": {"rules_mode": "custom", "rules": [own_rule]}}}
        applied = []

        def nft(args, **kw):
            if "-j" in args:
                marker = {"rule": {"comment": nftgen.racct_marker("awg0")}}
                return subprocess.CompletedProcess(args, 0, json.dumps({"nftables": [marker]}))
            applied.append(Path(args[-1]).read_text())
            return subprocess.CompletedProcess(args, int("goto" in applied[-1]), "", "")

        target.ns.side_effect = nft
        with tempfile.TemporaryDirectory() as d, mock.patch("app.engine.tunnels.RUN_DIR", d):
            e._account_rules(target, st)
            self.assertEqual(e.racct_state, "light")
            self.assertNotIn("update @", applied[-1])
            target.ns.reset_mock()
            e._account_rules(target, st)
            target.ns.assert_not_called()
            own_rule.update(quota=100, quota_action="notify")
            e._account_rules(target, st)
            self.assertEqual(e.racct_state, "ok")
            self.assertIn("goto", applied[-2])
            self.assertEqual(applied[-1].count("update @down"), 49)
            own_rule.clear()
            global_rule["quota"] = 100
            self.assertFalse(e._light_stats(st))
            global_rule.clear()
            e._account_rules(target, st)
            self.assertEqual(e.racct_state, "light")
            st["settings"].clear()
            self.assertFalse(e._light_stats(st))


class ProbeTest(unittest.TestCase):
    def test_busy_batch_spreads_but_keeps_checks_and_bounds_icmp_delay(self):
        target = mock.Mock()
        target.ns.return_value = subprocess.CompletedProcess([], 0, "[null, null]")
        a, b = UpRT(1, "conf", "node"), UpRT(2, "conf", "node")
        a.probe_load = (900, {"high": True})
        a.group_icmp_due = b.group_icmp_due = 100
        batch = [(a, "192.0.2.1", True, None), (b, "192.0.2.2", False, None)]
        with mock.patch("time.time", return_value=910), mock.patch("time.monotonic", return_value=150):
            TunnelsMixin._probe_group_batch(target, batch)
            self.assertIn("--spread", target.ns.call_args.args[0])
            jobs = json.loads(target.ns.call_args.kwargs["input"])
            self.assertEqual([x[2:] for x in jobs], [["", True], ["", False]])
            self.assertEqual(a.group_icmp_due, 100)
        with mock.patch("time.time", return_value=950), mock.patch("time.monotonic", return_value=190):
            TunnelsMixin._probe_group_batch(target, batch)
            jobs = json.loads(target.ns.call_args.kwargs["input"])
            self.assertEqual([x[2] for x in jobs], ["192.0.2.1", "192.0.2.2"])
        with mock.patch("time.time", return_value=901 + PROBE_STALE):
            TunnelsMixin._probe_group_batch(target, batch)
            self.assertNotIn("--spread", target.ns.call_args.args[0])

    def test_tunnel_packets_and_counter_reset(self):
        before = (1, None, (10, 20, 100, 200))
        after = (3, None, (10, 20, 500, 300))
        self.assertEqual(probe._load(before, after), dict(
            duration_ms=2000, rx_mbps=0, tx_mbps=0, rx_pps=200, tx_pps=50))
        self.assertNotIn("rx_pps", probe._load(before, (2, None, (10, 20, 0, 200))))


class HostTest(unittest.TestCase):
    def test_cpu_breakdown(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "stat"
            path.write_text("cpu  0 0 0 0 0 0 0 0 0\n")
            meter = hostnet.CpuMeter(path)
            path.write_text("cpu  20 0 10 5 5 0 50 10 5\n")
            self.assertEqual(meter.details(), {"cpu": 90, "softirq": 50, "steal": 10})
            self.assertEqual(meter.percent(), 90)

    def test_uplink_uses_default_route_and_rebases(self):
        with tempfile.TemporaryDirectory() as d, mock.patch("time.monotonic", side_effect=[1, 1.1, 3, 5, 7, 42, 44]):
            root = Path(d)
            routes = root / "route"
            route = "{} 00000000 00000000 0003 0 0 {} 00000000\n"
            routes.write_text(route.format("eth0", 10) + route.format("eth1", 1))
            (root / "eth1/queues/rx-0").mkdir(parents=True)
            (root / "eth1/queues/tx-0").mkdir()
            (root / "eth1/mtu").write_text("1500")
            dev = root / "dev"
            dev.write_text(" eth1: 0 5 0 0 0 0 0 0 0 1\n")
            meter = hostnet.UplinkMeter(root, root)
            initial = dict(iface="eth1", mtu=1500, rx_queues=1, tx_queues=1)
            self.assertEqual(meter.sample(), initial)
            dev.write_text(" eth1: 0 405 0 0 0 0 0 0 0 201\n")
            self.assertEqual(meter.sample(), initial)
            self.assertEqual(meter.sample(), dict(initial, rx_pps=200, tx_pps=100))
            dev.write_text(" eth1: 0 1 0 0 0 0 0 0 0 0\n")
            self.assertEqual(meter.sample(), initial)
            routes.write_text(route.format("eth0", 1))
            dev.write_text("eth0: 0 80 0 0 0 0 0 0 0 75\n")
            self.assertEqual(meter.sample(), {"iface": "eth0"})
            self.assertEqual(meter.sample(), {"iface": "eth0"})
            routes.unlink()
            self.assertIsNone(meter.sample())

import unittest
from types import SimpleNamespace
from unittest import mock

from app.balance import Balancer, GroupBalancer
from app.engine.node_health import NodeMonitor
from app.probe import TARGETS, direct_sample


class NodeMonitorTest(unittest.TestCase):
    def test_slowest_direct_response_counts_replies_only(self):
        for timings, expected, fastest, slowest in (([24.1, 479.8], [24, 480], 24, 480),
                                                     ([47, TimeoutError()], [47, None], 47, 47),
                                                     ([TimeoutError(), 0.1], [None, 0], 0, 0),
                                                     ([TimeoutError(), TimeoutError()], [None, None], None, None)):
            with self.subTest(timings=expected), mock.patch("app.probe.answer_ms", side_effect=timings):
                result = direct_sample()
                self.assertEqual(result["tls"], [sum(ms is not None for ms in expected), 2])
                self.assertEqual(result["tls_ms"], expected)
                self.assertEqual(result["max_latency_ms"], slowest)
                self.assertEqual(result["latency_ms"], fastest)

    def test_partial_and_confirmed_direct_failure_are_distinct_from_shared_outage(self):
        monitor = NodeMonitor()
        monitor._publish({"tls": [1, 2], "latency_ms": 24, "route_missing": False}, 10)
        self.assertEqual(monitor._view([], 10)["status"], "partial")

        failed = {"tls": [0, 2], "latency_ms": None, "route_missing": False}
        monitor._publish(failed, 40)
        self.assertEqual(monitor._view([], 40)["status"], "confirming")
        monitor._publish(failed, 70)
        node = monitor._view([], 70)
        self.assertEqual(node["status"], "direct")
        self.assertFalse(node["hold"])

    def test_shared_hold_requires_a_known_direct_path_and_two_recent_exits(self):
        monitor = NodeMonitor()
        good = {"tls": [2, 2], "latency_ms": 24, "route_missing": False}
        failed = {"tls": [0, 2], "latency_ms": None, "route_missing": False}
        monitor._publish(good, 10)
        monitor._publish(failed, 40)
        monitor._publish(failed, 70)
        broken = {"at": 69, "tls": [0, 2], "_endpoint": "192.0.2.1"}
        other = {**broken, "_endpoint": "192.0.2.2"}
        self.assertEqual(monitor._view([broken, {**other, "at": 20}], 70)["status"], "direct")
        self.assertFalse(monitor._view([broken, broken], 70)["hold"])
        self.assertEqual(monitor._view([broken, other], 70)["status"], "shared")

        monitor._publish(good, 100)
        self.assertEqual(monitor._view([], 100)["status"], "recovering")
        monitor._publish(good, 130)
        self.assertFalse(monitor._view([], 130)["hold"])
        self.assertEqual(monitor._view([], 250), {"status": "checking", "hold": False})

    def test_a_healthy_majority_prevents_or_clears_a_shared_hold(self):
        monitor = NodeMonitor()
        monitor._publish({"tls": [2, 2], "latency_ms": 24, "route_missing": False}, 10)
        failed = {"tls": [0, 2], "latency_ms": None, "route_missing": False}
        monitor._publish(failed, 40)
        monitor._publish(failed, 70)
        broken = [{**failed, "at": 69, "_endpoint": f"192.0.2.{i}"} for i in range(1, 3)]
        recovered = [{"at": 69, "_endpoint": f"192.0.2.{i}", "tls": [2, 2]} for i in range(3, 6)]
        self.assertFalse(monitor._view(broken + recovered, 70)["hold"])
        self.assertTrue(monitor._view(broken, 70)["hold"])
        self.assertFalse(monitor._view(broken + recovered, 70)["hold"])
        self.assertEqual(monitor._view(recovered, 70)["status"], "direct")

    def test_absence_of_direct_routing_at_startup_does_not_pause_an_isolated_node(self):
        monitor = NodeMonitor()
        failed = {"tls": [0, 2], "route_missing": True, "latency_ms": None}
        monitor._publish(failed, 30)
        monitor._publish(failed, 60)
        result = monitor._view([], 60)
        self.assertEqual(result["status"], "route")
        self.assertFalse(result["hold"])

    def test_direct_check_uses_no_exit_mark(self):
        monitor = NodeMonitor()
        monitor.key = "node"
        target = mock.Mock()
        target.ns.return_value = SimpleNamespace(
            returncode=0, stdout='{"tls":[2,2],"tls_ms":[92,21],"latency_ms":21,"max_latency_ms":92,"route_missing":false}')
        monitor._run(target, "node")
        self.assertEqual(target.ns.call_args.args[0][2:], ["0", "--node-health"])
        self.assertTrue(monitor.known_path)
        self.assertEqual(monitor.samples[-1]["max_latency_ms"], 92)
        self.assertEqual(monitor.samples[-1]["tls_ms"], [92, 21])

    def test_malformed_direct_check_does_not_replace_the_last_sample(self):
        monitor = NodeMonitor()
        monitor.key = "node"
        monitor._publish({"tls": [2, 2], "latency_ms": 21, "route_missing": False}, 30)
        target = mock.Mock()
        for output in ('{"tls":[0,0],"latency_ms":null,"route_missing":true}',
                       '{"tls":[0,2],"latency_ms":null}', '{"tls":[0,2],"latency_ms":-1,"route_missing":false}',
                       '{"tls":[2,2],"latency_ms":21,"max_latency_ms":10,"route_missing":false}',
                       '{"tls":[2,2],"tls_ms":[21,null],"latency_ms":21,"max_latency_ms":92,"route_missing":false}'):
            target.ns.return_value = SimpleNamespace(returncode=0, stdout=output)
            monitor._run(target, "node")
        self.assertEqual(monitor._view([], 32)["status"], "ok")
        self.assertEqual(len(monitor.samples), 1)

    def test_api_expires_the_sample_and_limits_pool_details_to_system_admin(self):
        from app.api import state

        target = SimpleNamespace(key="node", exists=True)
        sample = {"target_key": target.key, "at": 100, "tls": [1, 2], "tls_ms": [None, 70],
                  "latency_ms": 70, "max_latency_ms": 70, "affected": 3, "hold": True, "status": "recovering"}
        with mock.patch.object(state, "engine", SimpleNamespace(node_health=sample)):
            with mock.patch.object(state.time, "time", return_value=140):
                self.assertEqual(state._node_view(target, None, None)["affected"], 3)
                group_view = state._node_view(target, None, "team")
                self.assertNotIn("affected", group_view)
                self.assertEqual(group_view["max_latency_ms"], 70)
                self.assertEqual(group_view["tls_targets"], TARGETS)
                self.assertEqual(group_view["tls_ms"], [None, 70])
            with mock.patch.object(state.time, "time", return_value=300):
                self.assertEqual(state._node_view(target, None, "team"),
                                 {"service": "ok", "check_interval": 30, "tls_targets": TARGETS,
                                  "hold": False, "status": "checking"})


class BalanceHoldTest(unittest.TestCase):
    def test_pause_keeps_eligible_assignments_and_allows_necessary_reroutes(self):
        first = {"id": "first", "owner": "team", "quality": "lossy", "up": 100, "down": 100, "quota_used": 0}
        second = {**first, "id": "second", "quality": "stable"}
        owners = {"client": "team"}

        for balancer, plan in (
            (Balancer(), lambda b, members, hold: b.plan(members, list(owners), 1000, hold=hold)),
            (GroupBalancer(), lambda b, members, hold: b.plan(members, owners, Balancer(), .85, 1000, hold=hold)),
        ):
            with self.subTest(balancer=type(balancer).__name__):
                balancer.assign = {"client": "first"}
                self.assertEqual(plan(balancer, [first, second], True), {"client": "first"})
                self.assertEqual(plan(balancer, [first, second], False), {"client": "second"})
                balancer.assign = {"client": "first"}
                self.assertEqual(plan(balancer, [second], True), {"client": "second"})
                balancer.assign = {"client": "first"}
                self.assertEqual(plan(balancer, [{**first, "allowed_clients": set()}, second], True),
                                 {"client": "second"})

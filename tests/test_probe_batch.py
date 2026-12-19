"""One namespace entry for a round of exit checks, with per-socket routing."""
import json
import socket
import subprocess
import threading
import time
import unittest
from unittest import mock

from app import dnsproxy, nftgen, probe, sniproxy
from app.engine.common import UpRT
from app.engine.tunnels import TunnelsMixin


class ProbeBatchTests(unittest.TestCase):
    def test_round_in_one_process_preserves_owner_and_independent_icmp_schedule(self):
        target = mock.Mock()
        exits = [UpRT(i, "conf", "key") for i in range(1, 9)]
        exits[2].group_icmp_due = 0
        batch = [(r, f"192.0.2.{r.num}", False, f"group{r.num}") for r in exits]
        results = [{"tls": [2, 2], "udp": None, "endpoint": [3, 4], "latency_ms": i} for i in range(8)]
        results[1] = None
        results[4] = {"tls": [1, 1]}
        target.ns.return_value = subprocess.CompletedProcess([], 0, json.dumps(results))
        TunnelsMixin._probe_group_batch(target, batch)
        target.ns.assert_called_once()
        self.assertEqual(target.ns.call_args.args[0][-1], "--health-batch")
        jobs = json.loads(target.ns.call_args.kwargs["input"])
        for i, r in enumerate(exits):
            self.assertEqual(jobs[i], [nftgen.mark_for(r.num), r.iface, "192.0.2.3" if i == 2 else "", False])
            if results[i] is None or i == 4:
                self.assertFalse(r.group_probes)
                continue
            sample, = r.group_probes
            self.assertEqual(sample["latency_ms"], i)
            self.assertEqual(sample["_owner"], f"group{r.num}")
            self.assertEqual(sample["endpoint"], [3, 4] if i == 2 else None)
        old = [r.group_probes for r in exits]
        for failure in (subprocess.TimeoutExpired("probe", 12), subprocess.CompletedProcess([], 0, "[{}]"),
                        subprocess.CompletedProcess([], 1, ""), subprocess.CompletedProcess([], 0, "bad")):
            target.ns.side_effect = [failure]
            TunnelsMixin._probe_group_batch(target, batch)
            self.assertEqual(old, [r.group_probes for r in exits])

    def test_concurrent_routes_are_isolated_and_binding_failure_does_not_count_as_loss(self):
        barrier = threading.Barrier(2, timeout=3)
        seen = []

        def check(endpoint, udp, route):
            barrier.wait()
            s, _ = probe.sock("127.0.0.1", 443, kind=socket.SOCK_DGRAM, route=route)
            seen.append(s.setsockopt.call_args_list)
            return route

        def make_socket(*args):
            s = mock.Mock()
            def apply(level, key, value):
                if value == b"awgr2\0":
                    raise OSError("device gone")
            s.setsockopt.side_effect = apply
            return s

        with mock.patch.object(probe, "path_sample", check), mock.patch.object(socket, "socket", make_socket):
            self.assertEqual(probe.batch_sample([[101, "awgr1", "", True], [102, "awgr2", "", True]]),
                             [(101, "awgr1"), None])
        self.assertEqual(seen, [[mock.call(socket.SOL_SOCKET, probe.SO_MARK, 101),
                                 mock.call(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"awgr1\0")]])

    def test_tls_and_udp_use_the_same_route(self):
        route = (123, "awgr1")
        with mock.patch.object(probe, "answer_ms", return_value=7) as tls, \
                mock.patch.object(probe, "quic_sample", return_value=[3, 3]) as udp:
            probe.path_sample("", True, route)
            self.assertEqual([c.kwargs["route"] for c in tls.call_args_list], [route, route])
            self.assertEqual([c.args[1] for c in udp.call_args_list], [route, route])
        with self.assertRaises(ValueError):
            probe.batch_sample([[1, "x", "", False]] * (probe.BATCH_LIMIT + 1))

    def test_slots_released_after_timeout_or_thread_start_failure(self):
        engine = TunnelsMixin()
        engine._exit_incidents_loaded = True
        engine._exit_incidents = {}
        engine.node_health = {}
        engine.exit_availability = mock.Mock()
        engine.applied_hash = "applied"
        engine.rt = {str(n): UpRT(n, "conf", "key") for n in range(1, 10)}
        engine.health = {uid: {"endpoint": "192.0.2.1:99"} for uid in engine.rt}
        for r in engine.rt.values():
            r.started = time.time() - 60
        engine._group_probe_slots = threading.BoundedSemaphore(8)
        target = mock.Mock()
        target.ns.side_effect = subprocess.TimeoutExpired("probe", 12)
        st = {"routing": {}, "upstreams": [{"id": uid} for uid in engine.rt]}
        with mock.patch("app.engine.tunnels.config.DRY_RUN", False), mock.patch.object(threading.Thread, "start", threading.Thread.run):
            engine._update_group_health(target, st)
            self.assertEqual(len(json.loads(target.ns.call_args.kwargs["input"])), 8)
            with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError):
                engine._update_group_health(target, st)
        self.assertFalse(any(r.group_probe_busy or r.group_probes for r in engine.rt.values()))
        for _ in range(8):
            self.assertTrue(engine._group_probe_slots.acquire(False))

    def test_dns_tcp_nodelay_and_empty_handshake(self):
        with mock.patch.object(socket, "socket") as create:
            dnsproxy.Proxy._sock(socket.SOCK_DGRAM, 0)
            create.return_value.setsockopt.assert_not_called()
            dnsproxy.Proxy._sock(socket.SOCK_STREAM, 0)
            create.return_value.setsockopt.assert_called_once_with(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with self.assertRaises(sniproxy.IncompleteClientHello):
            sniproxy.tls_sni(b"\x16\x03\x01\x00\x00")

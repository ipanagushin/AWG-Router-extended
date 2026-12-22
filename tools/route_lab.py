"""Isolated Linux route-cache regression and optional flowtable experiment.

Run: unshare -Urn python3 -B tools/route_lab.py [--benchmark] [--flowtable] (Python 3.12+).
All links, rules and traffic are confined to newly created network namespaces.
"""
import argparse
import json
import os
from pathlib import Path
import socket
from statistics import median
import subprocess
import sys
import time
from contextlib import ExitStack

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import nftgen  # noqa: E402


def run(*args, data=None):
    return subprocess.run(args, input=data, capture_output=True, check=True, text=True, timeout=10).stdout


def peer(stack, iface, subnet):
    child = subprocess.Popen(["unshare", "-n", "sh", "-c", "echo ready; exec sleep 90"], stdout=subprocess.PIPE)
    stack.enter_context(child)
    stack.callback(child.terminate)
    if child.stdout.readline() != b"ready\n":
        raise RuntimeError("namespace creation failed")
    ns = ["nsenter", "-t", str(child.pid), "-n", "--"]
    run("ip", "link", "add", iface, "type", "veth", "peer", "name", "eth0", "netns", str(child.pid))
    run("ip", "address", "add", subnet + ".1/24", "dev", iface)
    run("ip", "link", "set", iface, "up")
    run(*ns, "ip", "address", "add", subnet + ".2/24", "dev", "eth0")
    run(*ns, "ip", "link", "set", "eth0", "up")
    run(*ns, "ip", "route", "add", "default", "via", subnet + ".1")
    return child.pid


def socket_in(pid, kind):
    with open("/proc/self/ns/net") as home, open(f"/proc/{pid}/ns/net") as target:
        os.setns(target.fileno(), os.CLONE_NEWNET)
        try:
            return socket.socket(socket.AF_INET, kind)
        finally:
            os.setns(home.fileno(), os.CLONE_NEWNET)


def connect_in(pid, listen=False):
    s = socket_in(pid, socket.SOCK_STREAM)
    s.settimeout(3)
    if listen:
        s.bind(("198.18.2.2", 9020))
        s.listen()
    else:
        s.connect(("198.18.2.2", 9020))
    return s


def install(cache, action=1, count=48, first_match=False):
    lists = {str(i): [f"198.19.{i}.0/24"] for i in range(count)}
    if first_match:
        lists["0"] = ["198.18.2.2/32"]
    policy = {"rules": [([i], 1 if first_match and i == "0" else "block") for i in lists],
              "default": action, "slots": list(range(count))}
    rules = nftgen.generate("awg0", lists, [{"num": 1, "allowed_ips": ["198.18.1.2"]}],
                            policy, {}, route_cache=cache, labels=True)
    run("nft", "-f", "-", data=rules)


def packet_count(name):
    rules = json.loads(run("nft", "-j", "list", "counter", "ip", "awgr", name))["nftables"]
    return next(row["counter"]["packets"] for row in rules if "counter" in row)


def benchmark(client, remote):
    """Same established UDP stream, alternating order, no extra instrumentation."""
    with socket_in(client, socket.SOCK_DGRAM) as sender, socket_in(remote, socket.SOCK_DGRAM) as receiver:
        target = ("198.18.2.2", 9022)
        receiver.bind(target)
        sender.connect(target)
        sender.settimeout(1)
        receiver.settimeout(1)
        data = b"x" * 256
        for count, first in ((8, True), (8, False), (16, False), (32, False), (48, False)):
            times = {True: [], False: []}
            for rep in range(9):
                for cached in (bool(rep % 2), not rep % 2):
                    install(cached, count=count, first_match=first)
                    for _ in range(3):
                        sender.send(data)
                        packet, peer_addr = receiver.recvfrom(1024)
                        receiver.sendto(packet, peer_addr)
                        if sender.recv(1024) != data:
                            raise RuntimeError("bad warm-up echo")
                    start = time.perf_counter_ns()
                    for _ in range(200):
                        for _ in range(40):
                            sender.send(data)
                        for _ in range(40):
                            receiver.recv(1024)
                    times[cached].append((time.perf_counter_ns() - start) / 8000)
            linear, cached = median(times[False]), median(times[True])
            print(count, "first" if first else "default", "median ns/datagram", round(linear), round(cached),
                  "change", round(100 * (cached / linear - 1), 1), "%")


def trial(stack, client, server, name):
    s = stack.enter_context(connect_in(client))
    other = stack.enter_context(server.accept()[0])
    other.settimeout(3)
    data = b"x" * 32768
    buf = memoryview(bytearray(len(data)))
    started = time.monotonic()
    for _ in range(512):
        s.sendall(data)
        n = 0
        while n < len(data):
            size = other.recv_into(buf[n:])
            if not size:
                raise RuntimeError("unexpected EOF")
            n += size
        if buf != data:
            raise RuntimeError("corrupt payload")
    print(name, "16 MiB", round(1000 * (time.monotonic() - started), 1), "ms")
    return s, other


def udp_trial(client, remote):
    source, target = "198.18.1.2", ("198.18.2.2", 9021)
    lists = {str(i): [f"198.19.{i}.0/24"] for i in range(8)}
    lists["8"] = [target[0] + "/32"]
    policy = {"rules": [([i], "block" if i != "8" else 1) for i in lists],
              "default": "block", "slots": list(range(9)), "lims": [None] * 8 + [0]}
    rules = nftgen.generate("awg0", lists, [{"num": 1, "allowed_ips": [source]}], policy, {},
                            limits={0: (0, 4096)}, route_cache=True, labels=True)
    # Force insertion failure for the second flow. Check the mark explicitly as the
    # destination is reachable over the connected route even without policy routing.
    run("nft", "-f", "-", data=rules.replace("size 32768", "size 1") + """
add counter ip awgr evaluated
insert rule ip awgr p_global counter name evaluated
insert rule ip awgr c_forward iifname "awg0" meta mark != 0x2001 drop
""" + nftgen.acct_ruleset("awg0") + nftgen.racct_ruleset("awg0", [*range(9), 63]))

    def totals():
        def table(name):
            return json.loads(run("nft", "-j", "list", "table", "ip", name))
        acct = nftgen.parse_acct(table(nftgen.ACCT_TABLE), "awg0")
        racct = nftgen.parse_racct(table(nftgen.RACCT_TABLE), "awg0")
        if acct != {(source, "awgr1"): racct[(source, 8)]} or len(racct) != 1:
            raise RuntimeError(f"inconsistent accounting: {acct}, {racct}")
        return acct[(source, "awgr1")]

    with ExitStack() as stack:
        server, first, second = [stack.enter_context(socket_in(pid, socket.SOCK_DGRAM))
                                 for pid in (remote, client, client)]
        server.bind(target)
        server.settimeout(.3)

        def exchange(sock):
            sock.settimeout(.5)
            for _ in range(5):
                sock.sendto(b"a" * 100, target)
                data, peer = server.recvfrom(1024)
                server.sendto(data, peer)
                if sock.recv(1024) != b"a" * 100:
                    raise RuntimeError("bad echo")

        exchange(first)
        if packet_count("evaluated") != 2 or totals() != [640, 640]:
            raise RuntimeError("UDP cache or accounting mismatch")
        exchange(second)
        if packet_count("evaluated") != 7 or totals() != [1280, 1280]:
            raise RuntimeError("full map fallback failed")
        for _ in range(50):
            first.sendto(b"x" * 1000, target)
        received = 0
        try:
            while server.recv(1024):
                received += 1
        except TimeoutError:
            pass
        if not 0 < received < 50 or totals() != [1280 + received * 1028, 1280] or packet_count("evaluated") != 7:
            raise RuntimeError(f"limit or counters failed with {received} datagrams")
        # Allow token replenishment. A control packet must pass before revocation.
        first.sendto(b"test", target)
        if server.recv(1024) != b"test":
            raise RuntimeError("limit did not recover")
        before = totals()
        run("nft", "-f", "-", data=f"delete element ip awgr exit_clients_1 {{ {source} }}\n")
        first.sendto(b"test", target)
        try:
            server.recv(1024)
            raise RuntimeError("revocation bypassed")
        except TimeoutError:
            pass
        if totals() != before or packet_count("evaluated") != 7:
            raise RuntimeError("unexpected counters on revocation")
        print("UDP cache, full map, access revocation, rate limit and both accounting tables verified")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--flowtable", action="store_true")
    parser.add_argument("--benchmark", action="store_true")
    args = parser.parse_args()
    os.unshare(os.CLONE_NEWNET)
    with ExitStack() as stack:
        client = peer(stack, "awg0", "198.18.1")
        remote = peer(stack, "awgr1", "198.18.2")
        server = stack.enter_context(connect_in(remote, True))
        run("sysctl", "-qw", "net.ipv4.ip_forward=1")
        if args.benchmark:
            benchmark(client, remote)
        udp_trial(client, remote)
        install(False)
        trial(stack, client, server, "linear")
        install(True)
        run("nft", "-f", "-", data="""
add counter ip awgr evaluated
add counter ip awgr accounted
insert rule ip awgr p_global counter name evaluated
insert rule ip awgr c_forward iifname "awg0" ct label 63 counter name accounted
""")
        s, other = trial(stack, client, server, "cached")
        full, forwarded = packet_count("evaluated"), packet_count("accounted")
        print("policy evaluations", full, "labelled forwarded packets", forwarded)
        if not 0 < full < forwarded:
            raise RuntimeError("no cache hits with preserved accounting labels")
        if "198.18.1.2" not in run("nft", "list", "map", "ip", "awgr", "route_cache"):
            raise RuntimeError("cache entry missing")
        install(True, "block")
        if "198.18.1.2" in run("nft", "list", "map", "ip", "awgr", "route_cache"):
            raise RuntimeError("stale route")
        other.settimeout(.5)
        s.sendall(b"x")
        try:
            if other.recv(1):
                raise RuntimeError("policy change bypassed")
        except TimeoutError:
            pass
        print("policy reload blocked the established stream")
        if args.flowtable:
            install(False)
            run("nft", "-f", "-", data="""table ip lab {
 flowtable ft {
  hook ingress priority 0
  devices = { awg0, awgr1 }
 }
 chain test_forward {
  type filter hook forward priority 50; policy accept;
  ct state established meta l4proto tcp flow add @ft
  counter
 }
}
""")
            trial(stack, client, server, "flowtable")
            print(run("nft", "list", "chain", "ip", "lab", "test_forward"))


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.stderr or str(exc))

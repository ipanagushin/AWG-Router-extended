"""Локальный запуск панели на имитации сервера AWG."""
from __future__ import annotations

import argparse
import json
import math
import os
import time
from pathlib import Path
from types import SimpleNamespace


def demo_request(body, account=None):
    return SimpleNamespace(account=account, json=lambda: body)


def demo_exit_config(kind, host):
    if kind == "socks5":
        return f"socks5://{host}:1080"
    return (
        f"[Interface]\nPrivateKey = {'A' * 43}=\nAddress = 10.77.0.3/32\n\n"
        f"[Peer]\nPublicKey = {'B' * 42}E=\nEndpoint = {host}:51820\n"
        "AllowedIPs = 0.0.0.0/0\nPersistentKeepalive = 25\n"
    )


def seed_showcase():
    from .api import auth, exits, routing
    from .panel import engine, store
    from .store import Store

    own, guest = "demo-admin", "demo-partner"
    auth.create_account(guest, "demo-partner")
    engine.target = engine._fake
    for client in engine.srv.list_clients(engine.target):
        engine.srv.delete_client(client["public_key"])

    definitions = (
        ("fra", "Frankfurt", own, "awg", 200, 80, 240),
        ("ams", "Amsterdam", guest, "socks5", 120, 50, 180),
        ("sto", "Stockholm", own, "awg", 100, 40, None),
        ("par", "Paris", guest, "awg", 160, 60, None),
    )
    upstreams = {}
    for number, (key, name, owner, kind, down, up, quota) in enumerate(definitions, 20):
        uid = exits.add_upstream(demo_request({
            "name": name, "config": demo_exit_config(kind, f"203.0.113.{number}"),
            "rate_down": down, "rate_up": up, "quota_gb": quota, "quic": kind == "socks5",
        }, owner))["id"]
        upstreams[key] = uid
    for key, recipient in (("fra", guest), ("ams", own)):
        exits.edit_exit_sharing(demo_request({
            "group": recipient, "enabled": True, "expected_revision": None,
        }), upstreams[key])

    def prepare_exits(st):
        for key, uid in upstreams.items():
            Store.upstream(st, uid).update(verified=True, enabled=key != "sto")

    store.mutate(prepare_exits)
    records = store.peek(lambda st: {key: dict(Store.upstream(st, uid)) for key, uid in upstreams.items()})

    cidrs = routing.add_list(demo_request({
        "name": "Build infrastructure", "kind": "manual", "source": "198.51.100.0/24",
    }))["id"]
    domains = routing.add_list(demo_request({
        "name": "Studio services", "kind": "domains", "source": "studio.example\nbuild.example",
    }))["id"]
    routing.put_routing(demo_request({
        "default": "direct",
        "rules": [
            {"lists": [cidrs], "outbound": "auto", "comment": "Follow each client's balanced exit"},
            {"lists": [domains], "outbound": "auto", "comment": "Use the same exit for studio domains"},
        ],
    }))

    engine.reconcile()
    peers, rates, assigned, volumes = {}, {}, {}, {}
    interfaces = {key: f"awgr{record['num']}" for key, record in records.items()}
    interfaces["direct"] = "eth0"
    for name, owner, route, links, month_gib in (
        ("Design Laptop", own, "fra", {"fra": (7, 42), "ams": (1, 6)}, 38),
        ("Build Workstation", own, "fra", {"fra": (12, 59)}, 64),
        ("Travel Phone", own, "ams", {"ams": (3, 15)}, 12),
        ("Meeting Tablet", own, "fra", {}, 5),
        ("Lab Router", own, None, {}, 2),
        ("Workshop Laptop", guest, "par", {"par": (5, 28)}, 27),
        ("Workshop Phone", guest, "fra", {"fra": (1, 8)}, 9),
        ("Admin Laptop", None, None, {"direct": (1, 5)}, 7),
    ):
        pk = engine.srv.add_client(name, owner=owner)
        peers[name] = (pk, owner)
        if route:
            assigned[pk] = upstreams[route]
        rates[pk] = [[interfaces[key], up * 125_000, down * 125_000] for key, (up, down) in links.items()]
        used_routes = links.keys() if links else (route or "direct",)
        volumes[pk] = (month_gib, tuple(interfaces[key] for key in used_routes))

    now = time.time()
    travel = peers["Travel Phone"][0]
    meeting = peers["Meeting Tablet"][0]

    def prepare_clients(st):
        st["clients"][travel] = {**Store.pin_fields(upstreams["ams"], shared=True), "fixed_fallback": "auto"}
        st["clients"][meeting] = {"fixed_exit": upstreams["sto"], "fixed_fallback": "auto"}
        st["limits"][travel] = {"quota": 25 * 1024**3, "period": "month", "expires": int(now) + 2 * 86400}
        st["limits"][meeting] = {"quota": 20 * 1024**3, "period": "total"}

    store.mutate(prepare_clients)
    details = engine.srv.list_clients(engine.target)
    routes = {interfaces[key]: uid for key, uid in upstreams.items()} | {"eth0": "direct"}
    seed_traffic(engine.traffic, details, volumes, routes, now)
    engine.srv.set_enabled_many({peers["Lab Router"][0]: False})
    seed_speed(engine.traffic, rates, {pk: owner for pk, owner in peers.values()}, now)
    seed_journal(engine.balance_journal, records, peers, now)

    probes = {
        upstreams["fra"]: {
            "latency_ms": 24, "tls_ms": [19, 24], "endpoint": [4, 4], "endpoint_loss_pct": 0,
            "udp": [[3, 3], [3, 3]], "udp_loss_pct": 0,
        },
        upstreams["ams"]: {
            "latency_ms": 71, "tls_ms": [58, 71], "endpoint": [3, 4], "endpoint_loss_pct": 25,
            "udp": [[2, 3], [3, 3]], "udp_loss_pct": 17,
        },
        upstreams["par"]: {"latency_ms": 38, "tls_ms": [31, 38], "udp": [[3, 3], [3, 3]], "udp_loss_pct": 0},
    }
    seed_incidents(engine.exit_journal, records, probes, now)
    return {"rates": {c["ip"]: rates[c["public_key"]] for c in details}, "assigned": assigned, "probes": probes}


def seed_traffic(traffic, details, volumes, routes, now):
    # У каждого клиента есть накопленный трафик и статистика по тем же выходам.
    counters = {}
    clients = []
    for client in details:
        pk = client["public_key"]
        gib, interfaces = volumes[pk]
        amount = gib * 1024**3 // len(interfaces)
        up, down = amount // 5, amount - amount // 5
        counters.update({(client["ip"], interface): [up, down] for interface in interfaces})
        clients.append({**client, "live": {"rx": up * len(interfaces), "tx": down * len(interfaces)}})
    past = now - 32 * 86400
    owners = {client["ip"]: client["public_key"] for client in clients}
    traffic.update([{**client, "live": {"rx": 0, "tx": 0}} for client in clients], past)
    traffic.update(clients, past)
    traffic.update_outs(counters, routes.get, owners, fresh=True, now=past)
    for client in clients:
        client["live"] = {direction: amount * 2 for direction, amount in client["live"].items()}
    traffic.update(clients, now)
    traffic.update_outs({key: [up * 2, down * 2] for key, (up, down) in counters.items()}, routes.get, owners, now=now)
    traffic.take_recent()
    traffic.save()


def seed_journal(journal, upstreams, peers, now):
    from .balance_journal import DAY, utc_stamp

    start = int(now) // 86400 * 86400
    earlier = (
        (6 * DAY, "Design Laptop", "fra", "ams", "high_latency", "applied"),
        (4 * DAY, "Workshop Phone", "par", "fra", "sustained_load", "applied"),
        (3 * DAY, "Travel Phone", "fra", "ams", "return_shared", "applied"),
        (DAY, "Meeting Tablet", "sto", "fra", "exit_disabled", "applied"),
    )
    recent = (
        (14400, "Workshop Laptop", "fra", "par", "return_own", "applied"),
        (9800, "Build Workstation", "fra", "ams", "sustained_load", "applied"),
        (7100, "Travel Phone", "fra", "ams", "return_shared", "applied"),
        (4200, "Build Workstation", "ams", "fra", "return_own", "applied"),
        (3600, "Design Laptop", "ams", "fra", "high_latency", "failed"),
        (2800, "Design Laptop", "ams", "fra", "high_latency", "applied"),
    )
    samples = [(now - age, *row) for age, *row in earlier]
    samples.extend((now - age * min(now - start, 3600) / 14400, *row) for age, *row in recent)
    for at, name, src, dst, reason, status in samples:
        source, target = upstreams[src], upstreams[dst]
        pk, owner = peers[name]
        event = {"at": at, "utc": utc_stamp(at), "batch": str(int(at * 1000)), "scope": "group",
                       "client": pk, "client_name": name, "group": owner, "reason": reason, "status": status,
                       "from": source["id"], "from_owner": source["owner"], "from_name": source["name"],
                       "to": target["id"], "to_owner": target["owner"], "to_name": target["name"],
                       "threshold_pct": 85, "source_load_pct": 93 if reason == "sustained_load" else None,
                       "destination_load_pct": 38, "sustained_seconds": 140 if reason == "sustained_load" else None,
                       "error": "Demo: apply timed out" if status == "failed" else None}
        journal.append([event], at)


def seed_incidents(journal, exits, probes, now):
    from .balance_journal import utc_stamp

    for elapsed, key, signal, previous, status, overrides in (
        (26 * 3600, "fra", "path", "stable", "slow", {"latency_ms": 230, "tls_ms": [208, 230]}),
        (25 * 3600, "fra", "path", "slow", "stable", {}),
        (300, "ams", "endpoint", "stable", "lossy", {}),
        (240, "ams", "path", "stable", "lossy", {}),
    ):
        exit_record = exits[key]
        at = now - elapsed
        probe = {"tls": [2, 2], **probes[exit_record["id"]], **overrides, "at": at}
        journal.append([{"at": at, "utc": utc_stamp(at), "exit": exit_record["id"], "name": exit_record["name"],
                         "owner": exit_record["owner"], "signal": signal, "status": status, "previous": previous,
                         "probe": probe}], at)


def seed_speed(traffic, rates, owners, now):
    active = [{"public_key": pk, "enabled": True, "live": {"rx": 0, "tx": 0}}
              for pk, links in rates.items() if links]
    end = int(now) // 30 * 30
    times = [ts for day in range(13, 0, -1) for ts in (end - day * 86400 - 30, end - day * 86400)]
    hour_start = end // 3600 * 3600
    for hours_ago in range(23, 0, -1):
        if hours_ago not in (6, 7, 17):
            stamp = hour_start - hours_ago * 3600 + 1200
            times.extend((stamp - 30, stamp))
    times.extend(range(end - 900, end + 1, 30))
    for i, stamp in enumerate(times):
        for j, c in enumerate(active):
            up, down = (sum(link[k] for link in rates[c["public_key"]]) for k in (1, 2))
            c["live"]["tx"] += round((0.82 + 0.35 * math.sin(i / 3 + j)) * down * 30)
            c["live"]["rx"] += round((0.78 + 0.30 * math.cos(i / 4 + j)) * up * 30)
        traffic.sample_speed(active, "demo-history", owners, now=stamp, monotonic=stamp)
    traffic.save()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local AWG Router demo")
    parser.add_argument("--port", default=8080, type=int, help="Local HTTP port (default: 8080)")
    parser.add_argument("--data-dir", default=Path(__file__).resolve().parents[1] / "demo" / "showcase", type=Path,
                        help="Separate directory for demo data (default: demo/showcase/ in the checkout)")
    parser.add_argument("--telegram", action="store_true",
                        help="Enable group notifications and scheduled broadcasts using the configured Telegram bot")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    data_dir = args.data_dir.resolve()
    fresh = not any((data_dir / name).exists() for name in ("state.json", "demo-root"))
    os.environ.update(DRY_RUN="1", DATA_DIR=str(data_dir), PANEL_HOST="127.0.0.1",
                      PANEL_PORT=str(args.port), PANEL_USERNAME="admin", PANEL_PASSWORD="demo", PANEL_PASSWORD_HASH="",
                      PANEL_BASE_PATH="", PANEL_PUBLIC_URL="",
                      PUBLIC_HOST="203.0.113.5", TLS_MODE="off")
    from .main import run
    from .api import auth
    from .panel import engine, store

    if not store.peek(lambda st: "demo-admin" in st.get("panel_accounts", {})):
        auth.create_account("demo-admin", "demo-admin")
    fixture = data_dir / "balance-demo.json"
    if fresh:
        fixture.write_text(json.dumps(seed_showcase()), encoding="utf-8")
    if fixture.exists():
        demo = json.loads(fixture.read_text(encoding="utf-8"))
        engine._fake.accounting_rates = demo["rates"]
        probes = demo.get("probes", {})
        engine._fake.probe_samples = probes
        if probes and (fresh or not engine.exit_availability.path.exists()):
            seed_exit_availability(engine.exit_availability, store.snapshot()["upstreams"], probes)
        engine.group_balancer.assign = demo["assigned"]
        engine.group_balancer.moved = dict.fromkeys(demo["assigned"], time.monotonic())
        engine._group_applied = dict(demo["assigned"])
    print(f"Demo: http://127.0.0.1:{args.port}/  admin / demo, demo-admin / demo-admin", flush=True)
    run(demo_telegram=args.telegram)


def seed_exit_availability(availability, exits: list[dict], probes: dict) -> None:
    from .exit_availability import STEP, probe_signals

    now = time.time()
    latest = int(now) // STEP * STEP
    observations = []
    samples = []
    for u in exits:
        if u["id"] not in probes or not u.get("enabled", True):
            continue
        current = {"tls": [2, 2], "latency_ms": 35, **probes[u["id"]]}
        healthy = {**current, "tls": [2, 2], "udp": [[3, 3], [3, 3]],
                   "udp_loss_pct": 0, "endpoint": None, "endpoint_loss_pct": None}
        for i in range(24 * 3600 // STEP):
            elapsed = i + u["num"] * 2
            cycle = elapsed % 47
            if cycle in (16, 17) or elapsed % 71 in (32, 33, 34):
                continue
            for offset in range(0, STEP, 30):
                at = latest - i * STEP + offset
                if at >= int(now) // 30 * 30:
                    continue
                probe = {**(current if i < 2 else healthy), "at": at}
                if cycle in (9, 10) and i > 1:
                    probe.update(tls=[0, 2], tls_ms=[None, None], udp=[[0, 3], [0, 3]], udp_loss_pct=100, latency_ms=None)
                elif cycle in (6, 7, 8, 11, 20, 21, 22) and offset == 30 and i > 1:
                    probe.update(udp=[[2, 3], [3, 3]])
                identity = (at, u["id"], u.get("owner"))
                observations.append((*identity, probe_signals(probe, False)))
                samples.append((*identity, {"probe": probe, "udp_enabled": True}))
    availability.record(observations, now, samples=samples)


if __name__ == "__main__":
    main()

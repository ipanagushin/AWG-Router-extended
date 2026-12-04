"""Локальный запуск панели на имитации сервера AWG."""
from __future__ import annotations

import argparse
import json
import math
import os
import time
from pathlib import Path
from types import SimpleNamespace


def seed_balance_demo():
    from .api import auth, exits
    from .balance_journal import DAY, utc_stamp
    from .panel import engine, store
    from .store import Store

    own, guest = "demo-admin", "demo-partner"
    auth.create_account(guest, "demo-partner")
    engine.target = engine._fake
    definitions = {
        "fi": ("Финляндия", own, 100, 50), "se": ("Швеция", own, 120, 60),
        "de": ("Германия", own, 80, 40), "nl": ("Нидерланды", guest, 150, 75),
    }
    upstreams = {}
    for key, (name, owner, down, up) in definitions.items():
        uid = exits.add_upstream(SimpleNamespace(account=owner, json=lambda: {
            "name": name, "config": f"socks5://203.0.113.{20 + len(upstreams)}:1080",
            "rate_down": down, "rate_up": up,
        }))["id"]
        upstreams[key] = store.peek(lambda st: dict(Store.upstream(st, uid)))
        store.mutate(lambda st: Store.upstream(st, uid).update(verified=True))

    engine.reconcile()
    peers, rates, assigned = {}, {}, {}
    for name, owner, route, links in (
        ("Ноутбук", own, "fi", {"fi": (8, 41)}),
        ("Телефон", own, "fi", {"fi": (4, 17), "nl": (1, 7)}),
        ("Планшет", own, "nl", {"nl": (2, 19)}),
        ("Телевизор", own, "se", {}),
        ("Камера", own, None, {}),
        ("Рабочий ПК", own, "nl", {"nl": (5, 24)}),
        ("Гостевой ноутбук", guest, "fi", {"fi": (3, 18)}),
        ("Гостевой телефон", guest, "fi", {"fi": (1, 7)}),
        ("Домашний ПК", guest, "nl", {"nl": (2, 12)}),
    ):
        pk = engine.srv.add_client(name, owner=owner)
        c = next(c for c in engine.srv.list_clients(engine.target) if c["public_key"] == pk)
        peers[name] = (pk, owner)
        if route:
            assigned[pk] = upstreams[route]["id"]
        rates[c["ip"]] = [[f"awgr{upstreams[k]['num']}", int(up * 125_000), int(down * 125_000)]
                          for k, (up, down) in links.items()]

    def update(st):
        de = Store.upstream(st, upstreams["de"]["id"])
        de["enabled"] = False
        st["clients"][peers["Камера"][0]] = {"fixed_exit": de["id"], "fixed_fallback": "block"}
        st["clients"][peers["Планшет"][0]] = {"fixed_exit": de["id"], "fixed_fallback": "auto"}
    store.mutate(update)
    now = time.time()
    start = int(now) // 86400 * 86400
    earlier = (
        (6 * DAY, "Телевизор", "fi", "se", "high_latency", "applied"),
        (5 * DAY, "Домашний ПК", "nl", "fi", "sustained_load", "applied"),
        (4 * DAY, "Домашний ПК", "fi", "nl", "return_own", "applied"),
        (3 * DAY, "Планшет", "fi", "nl", "sustained_load", "applied"),
        (2 * DAY, "Планшет", "nl", "de", "return_own", "applied"),
        (DAY, "Рабочий ПК", "se", "fi", "exit_disabled", "applied"),
    )
    recent = (
        (14400, "Гостевой ноутбук", "nl", "se", "sustained_load", "applied"),
        (9800, "Рабочий ПК", "fi", "nl", "sustained_load", "applied"),
        (7100, "Гостевой ноутбук", "se", "fi", "high_latency", "applied"),
        (5900, "Гостевой телефон", "nl", "fi", "sustained_load", "applied"),
        (4700, "Телефон", "fi", "nl", "high_latency", "applied"),
        (3600, "Планшет", "de", "nl", "exit_disabled", "applied"),
        (2400, "Телефон", "nl", "fi", "return_own", "failed"),
        (2260, "Телефон", "nl", "fi", "return_own", "applied"),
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
        engine.balance_journal.append([event], at)
    details = engine.srv.list_clients(engine.target)
    active = [{"public_key": c["public_key"], "enabled": True, "live": {"rx": 0, "tx": 0}}
              for c in details if rates.get(c.get("ip"))]
    owners = {pk: owner for pk, owner in peers.values()}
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
            c["live"]["tx"] += round((8 + 6 * math.sin(i / 3 + j)) * 18_000_000)
            c["live"]["rx"] += round((3 + 2 * math.cos(i / 4 + j)) * 2_500_000)
        engine.traffic.sample_speed(active, "demo-history", owners, now=stamp, monotonic=stamp)
    engine.traffic.save()
    return {"rates": rates, "assigned": assigned}


def ensure_awg_demo_exit() -> str:
    from .api import exits
    from .panel import store

    owner, name = "demo-admin", "AWG без ICMP"
    config = (
        f"[Interface]\nPrivateKey = {'A' * 43}=\nAddress = 10.77.0.3/32\n\n"
        f"[Peer]\nPublicKey = {'B' * 42}E=\nEndpoint = 203.0.113.25:51820\n"
        "AllowedIPs = 0.0.0.0/0\nPersistentKeepalive = 25\n"
    )
    existing = store.peek(lambda st: next(
        (u["id"] for u in st["upstreams"] if u.get("owner") == owner and u["config"] == config), None
    ))
    if existing:
        return existing
    return exits.add_upstream(SimpleNamespace(account=owner, json=lambda: {
        "name": name, "config": config, "rate_down": 100, "rate_up": 50, "group_preference": "standby",
    }))["id"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local AWG Router demo")
    parser.add_argument("--port", default=8080, type=int, help="Local HTTP port (default: 8080)")
    parser.add_argument("--data-dir", default=Path(__file__).resolve().parents[1] / "demo", type=Path,
                        help="Separate directory for demo data (default: demo/ in the checkout)")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    data_dir = args.data_dir.resolve()
    fresh = not (data_dir / "state.json").exists()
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
        fixture.write_text(json.dumps(seed_balance_demo()), encoding="utf-8")
    if fixture.exists():
        demo = json.loads(fixture.read_text(encoding="utf-8"))
        engine._fake.accounting_rates = demo["rates"]
        awg_exit = ensure_awg_demo_exit()
        probes = {1: {"endpoint": [3, 4], "endpoint_loss_pct": 25, "udp": [[2, 3], [3, 3]], "udp_loss_pct": 0},
                  2: {"endpoint": [4, 4], "endpoint_loss_pct": 0, "udp": [[3, 3], [3, 3]], "udp_loss_pct": 0},
                  4: {"endpoint": [4, 4], "endpoint_loss_pct": 0, "tls": [1, 2],
                      "udp": [[2, 3], [2, 3]], "udp_loss_pct": 33}}

        def demo_quic(st):
            for u in st["upstreams"]:
                if u["num"] in probes and u.get("owner") in ("demo-admin", "demo-partner"):
                    u["quic"] = True

        store.mutate(demo_quic)
        exits = store.snapshot()["upstreams"]
        engine._fake.probe_samples = {u["id"]: probes[u["num"]] for u in exits
                                      if u["num"] in probes}
        awg_probe = {"endpoint": [0, 4], "udp": [[3, 3], [3, 3]], "udp_loss_pct": 0}
        engine._fake.probe_samples[awg_exit] = awg_probe
        if fresh or not engine.exit_availability.path.exists():
            awg_num = next(u["num"] for u in exits if u["id"] == awg_exit)
            seed_exit_availability(engine.exit_availability, exits, {**probes, awg_num: awg_probe})
        engine.group_balancer.assign = demo["assigned"]
        engine.group_balancer.moved = dict.fromkeys(demo["assigned"], time.monotonic())
        engine._group_applied = dict(demo["assigned"])
    print(f"Demo: http://127.0.0.1:{args.port}/  admin / demo, demo-admin / demo-admin", flush=True)
    run()


def seed_exit_availability(availability, exits: list[dict], probes: dict) -> None:
    from .exit_availability import STEP, probe_signals

    now = time.time()
    latest = int(now) // STEP * STEP
    observations = []
    samples = []
    for u in exits:
        if u["num"] not in probes or not u.get("enabled", True):
            continue
        current = {"tls": [2, 2], "latency_ms": 35, **probes[u["num"]]}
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
                    probe.update(tls=[0, 2], udp=[[0, 3], [0, 3]], udp_loss_pct=100, latency_ms=None)
                elif cycle in (6, 7, 8, 11, 20, 21, 22) and offset == 30 and i > 1:
                    probe.update(udp=[[2, 3], [3, 3]])
                identity = (at, u["id"], u.get("owner"))
                observations.append((*identity, probe_signals(probe, False)))
                samples.append((*identity, {"probe": probe, "udp_enabled": True}))
    availability.record(observations, now, samples=samples)


if __name__ == "__main__":
    main()

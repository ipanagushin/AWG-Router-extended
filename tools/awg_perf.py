"""Read-only Linux sampler for AWG Router. Run on the Docker host with Python 3.9+."""
import argparse
import collections
import datetime
import gzip
import json
import os
from pathlib import Path
import re
import subprocess
import time

PROC = Path("/proc")
TICKS = os.sysconf("SC_CLK_TCK")


def container(name):
    if name.isdecimal():
        return int(name)
    result = subprocess.run(["docker", "inspect", "--type", "container", "-f", "{{.State.Pid}}", "--", name],
                            capture_output=True, timeout=10)
    if result.returncode or not result.stdout.strip().isdigit() or int(result.stdout) <= 0:
        raise SystemExit(f"Cannot find running container {name}. Specify its host PID or name.")
    return int(result.stdout)


def group(pid):
    for line in (PROC / str(pid) / "cgroup").read_text().splitlines():
        if line.startswith("0::/") and line != "0::/" and ".." not in line.split("/"):
            path = Path("/sys/fs/cgroup") / line[4:]
            if (path / "cpu.stat").is_file():
                return path
    raise SystemExit("Run on the host with cgroup v2 and a dedicated container cgroup.")


def task(pid):
    fields = (PROC / str(pid) / "stat").read_bytes().rsplit(b") ", 1)[1].split()
    return int(fields[19]), int(fields[11]) + int(fields[12]), int(fields[13]) + int(fields[14])


def role(pid):
    # Only emit fixed labels. Never log arguments, peer names or process names.
    with (PROC / str(pid) / "cmdline").open("rb") as f:
        args = f.read(512).split(b"\0")
    exe = os.path.basename(args[0])
    if exe.startswith(b"python"):
        for arg in args[1:4]:
            label = {b"app.main": "panel", b"sniproxy.py": "sni", b"dnsproxy.py": "dns",
                     b"probe.py": "probe", b"app.health": "health"}.get(os.path.basename(arg))
            if label:
                return label
    return {b"amneziawg-go": "go", b"wireguard-go": "go", b"hev-socks5-tunnel": "socks",
            b"nft": "nft"}.get(exe, "other")


def sample_group(path):
    cpu = dict(line.split() for line in (path / "cpu.stat").read_text().splitlines())
    tasks = {}
    for pid in set((path / "cgroup.procs").read_text().split()):
        try:
            start, own, children = task(pid)
            tasks[pid, start] = (role(pid), own, children)
        except (OSError, IndexError, ValueError):
            continue  # short-lived command
    return int(cpu["usage_usec"]), int(cpu.get("throttled_usec", 0)), tasks


def group_delta(old, new, dt):
    result = {"cpu": round((new[0] - old[0]) / (10000 * dt), 2),
              "throttled_ms": round((new[1] - old[1]) / 1000, 2)}
    ticks = collections.Counter()
    seen = collections.Counter()
    for key, (name, own, children) in new[2].items():
        seen[name] += 1
        if key in old[2]:
            ticks[name] += own - old[2][key][1]
            ticks[name + "_waited"] += children - old[2][key][2]
    result["seen"] = seen
    result["task_cpu"] = {k: round(v * 100 / TICKS / dt, 2) for k, v in ticks.items() if v}
    return result


def host():
    with (PROC / "stat").open() as f:
        cpus = {}
        for line in f:
            if not line.startswith("cpu"):
                break
            key, *values = line.split()
            cpus[key] = list(map(int, values[:8]))
        return cpus


def cpu_delta(old, new):
    diff = [b - a for a, b in zip(old, new)]
    total = sum(diff)
    if total <= 0:
        return {}
    return {k: round(100 * v / total, 2) for k, v in {
        "busy": total - diff[3] - diff[4] - diff[7], "steal": diff[7], "iowait": diff[4],
        "softirq": diff[6], "user": diff[0] + diff[1], "system": diff[2]}.items()}


def host_delta(old, new):
    result = cpu_delta(old["cpu"], new["cpu"])
    result["max_core_busy"] = max((cpu_delta(old[k], new[k]).get("busy", 0)
                                   for k in old.keys() & new.keys() if k != "cpu"), default=None)
    try:
        lines = (PROC / "net/softnet_stat").read_text().splitlines()
        for idx, key in [(1, "softnet_drops"), (2, "time_squeeze")]:
            result[key] = sum(int(line.split()[idx], 16) for line in lines)
    except OSError:
        pass
    return result


def network(pid):
    net = PROC / str(pid) / "net"
    result = {}
    try:
        lines = (net / "snmp").read_text().splitlines()
        for header, values in zip(lines[::2], lines[1::2]):
            if header.startswith(("Tcp:", "Udp:")):
                for key, val in zip(header.split()[1:], values.split()[1:]):
                    if key in ("RetransSegs", "OutSegs", "InErrors", "RcvbufErrors", "SndbufErrors"):
                        result[key] = int(val)
        for line in (net / "dev").read_text().splitlines()[2:]:
            name, data = line.rsplit(":", 1)
            name = name.strip()
            if name == "lo":
                continue
            kind = "exit" if name.startswith("awgr") else "vpn" if name.startswith(("awg", "wg")) else "other"
            fields = data.split()
            if re.fullmatch(r"awgr[0-9]+", name):
                result.setdefault("exits", {})[name[4:]] = [int(fields[i]) for i in (0, 8, 2, 10, 3, 11)]
            for i, key in [(0, "rx"), (8, "tx"), (1, "rx_packets"), (9, "tx_packets"),
                           (3, "rx_drop"), (11, "tx_drop")]:
                k = kind + "_" + key
                result[k] = result.get(k, 0) + int(fields[i])
    except OSError:
        return None
    return result


def runtime(pid):
    root = PROC / str(pid) / "root/run/awgr"
    out = {}
    try:
        out["rules_write_ns"] = (root / "ruleset.nft").stat().st_mtime_ns
    except OSError:
        pass
    for name in ("dns", "sni"):
        try:
            with (root / (name + "-stats.json")).open("rb") as f:
                data = json.loads(f.read(1048576))
            keys = ("at", "queries", "cached", "errors", "refused", "direct_fallback", "set_added",
                    "conns", "active", "matched", "partial", "no_name", "quic_matched")
            out[name] = {k: data[k] for k in keys if type(data.get(k)) in (int, float)}
        except (OSError, ValueError, AttributeError):
            pass
    return out


def collect(args):
    router = container(args.router)
    groups = {"router": group(router)}
    if args.server != "host":
        server = container(args.server)
        groups["server"] = group(server)
    else:
        server = 1
    identities = {pid: task(pid)[0] for pid in (router, server)}
    if len(set(groups.values())) != len(groups):
        raise SystemExit("Expected distinct container cgroups.")
    os.umask(0o077)
    with gzip.open(args.output, "xt", compresslevel=1, encoding="utf-8") as f:
        def emit(obj):
            f.write(json.dumps(obj, separators=(",", ":")) + "\n")
            f.flush()

        emit({"version": 1, "cores": os.cpu_count(), "server": "container" if server != 1 else "host",
              "cpu_max": {k: (v / "cpu.max").read_text().strip() for k, v in groups.items()}})
        start = prev = time.monotonic()
        old_cpu = host()
        old = {k: sample_group(v) for k, v in groups.items()}
        deadline = start
        sampler = time.process_time()
        while deadline < start + args.seconds:
            deadline += 1
            time.sleep(max(0, deadline - time.monotonic()))
            if any(task(pid)[0] != identity for pid, identity in identities.items()):
                raise SystemExit("PID changed, restart sampling.")
            now = time.monotonic()
            dt = now - prev
            cpu = host()
            current = {k: sample_group(v) for k, v in groups.items()}
            row = {"utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds"),
                   "dt": round(dt, 3), "host": host_delta(old_cpu, cpu), "host_net": network(1),
                   "runtime": runtime(router)}
            if server != 1:
                row["server_net"] = network(server)
            for k in groups:
                row[k] = group_delta(old[k], current[k], dt)
            used = time.process_time()
            row["sampler_cpu"] = round(100 * (used - sampler) / dt, 3)
            sampler = used
            emit(row)
            old_cpu, old, prev = cpu, current, now
            deadline = max(deadline, now - 0.1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--router", default="awg-router", help="Router container name or host PID")
    parser.add_argument("--server", default="amnezia-awg2", help="AWG container name, host PID or 'host'")
    parser.add_argument("--seconds", type=int, default=3600)
    parser.add_argument("output", help="New .jsonl.gz file")
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("--seconds must be positive")
    try:
        collect(args)
    except KeyboardInterrupt:
        pass
    except (OSError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error)) from None

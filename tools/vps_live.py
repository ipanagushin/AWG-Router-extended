"""Fixed SSH command for passive VPS telemetry. No external commands or user-supplied paths."""
import datetime
import json
import os
import re
import sys
import time
from pathlib import Path

# With -I, only add the root-owned directory of the installed collector.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import awg_perf as perf  # noqa: E402


def voice(pid, port):
    """Only numeric queue sizes and drop counters for the selected local UDP port."""
    result = {}
    for family in ("udp", "udp6"):
        try:
            with (perf.PROC / str(pid) / "net" / family).open() as f:
                columns = next(f, "").split()
                if not columns or columns[-1] != "drops":
                    continue
                totals = dict(sockets=0, rx_queue=0, tx_queue=0, drops=0)
                for line in f:
                    fields = line.split()
                    if int(fields[1].split(":")[-1], 16) != port:
                        continue
                    tx, rx = fields[4].split(":")
                    totals["sockets"] += 1
                    totals["rx_queue"] += int(rx, 16)
                    totals["tx_queue"] += int(tx, 16)
                    totals["drops"] += int(fields[-1])
                result[family] = totals
        except (OSError, ValueError, IndexError):
            continue
    return result


def uplink():
    """Interfaces with an IPv4 default route in the main routing table."""
    try:
        net = perf.PROC / "net"
        devices = {r[0] for line in (net / "route").read_text().splitlines()[1:]
                   if len(r := line.split()) >= 8 and r[1] == r[7] == "00000000"}
        stats = []
        for line in (net / "dev").read_text().splitlines()[2:]:
            name, values = line.rsplit(":", 1)
            if name.strip() in devices:
                stats.append([int(n) for n in values.split()])
        keys = ("rx", "rx_packets", "rx_errors", "rx_drop", "rx_fifo", "rx_frame", "tx",
                "tx_packets", "tx_errors", "tx_drop", "tx_fifo", "collisions", "tx_carrier")
        return dict(zip(keys, (sum(row[i] for row in stats) for i in (*range(6), *range(8, 15))))) if stats else None
    except (OSError, ValueError, IndexError):
        return None


def pressure():
    result = {}
    for resource in ("cpu", "io", "memory"):
        try:
            for line in (perf.PROC / "pressure" / resource).read_text().splitlines():
                label, *values = line.split()
                if label in ("some", "full"):
                    result[resource + "_" + label] = int(values[-1].split("=")[1])
        except (OSError, ValueError, IndexError):
            continue
    return result


def identity(pid):
    try:
        return perf.task(pid)[0]
    except (OSError, IndexError, ValueError):
        return None


def duration(command):
    if not command:
        return 10
    if not re.fullmatch(r"sample [1-9][0-9]{0,3}", command):
        raise SystemExit("Expected: sample SECONDS (1..3600)")
    seconds = int(command.split()[1])
    if seconds > 3600:
        raise SystemExit("Maximum 3600 seconds")
    return seconds


def main(until, port, *targets):
    seconds = duration(os.environ.get("SSH_ORIGINAL_COMMAND", ""))
    if time.time() >= until:
        raise SystemExit("Expired")
    names = ("router", "server", "voice")
    pids = {}
    groups = {}
    quotas = {}
    for name, target in zip(names, targets):
        pid, start = map(int, target.split(":"))
        if pid > 0 and identity(pid) == start:
            pids[name] = (pid, start)
            if pid != 1:
                try:
                    path = perf.group(pid)
                    quotas[name] = (path / "cpu.max").read_text().strip()
                    groups[name] = path
                except (SystemExit, OSError):
                    pass
    print(json.dumps({"version": 1, "cores": os.cpu_count(), "cpu_max": quotas,
                      "available": list(pids), "clock_ticks": perf.TICKS}), flush=True)
    prev, used = time.monotonic(), time.process_time()
    cpu = perf.host()
    old = {}
    for i in range(seconds + 1):
        if i:
            time.sleep(max(0, prev + 1 - time.monotonic()))
        if time.time() >= until:
            return
        now = time.monotonic()
        dt = now - prev
        cur = perf.host()
        row = {"utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds"),
               "uplink": uplink(), "pressure_us": pressure(), "host_net": perf.network("self")}
        if i:
            row.update(dt=round(dt, 3), host=perf.host_delta(cpu, cur))
        for name, (pid, start) in pids.items():
            if identity(pid) != start:
                row[name + "_restarted"] = True
                continue
            if name == "voice":
                row["voice_udp"] = voice(pid, port)
            if name in ("voice", "server") and pid != 1:
                row[name + "_net"] = perf.network(pid)
            if name in groups:
                try:
                    new = perf.sample_group(groups[name])
                    if name in old:
                        row[name] = perf.group_delta(old[name], new, dt)
                    old[name] = new
                except OSError:
                    old.pop(name, None)
        current = time.process_time()
        if i:
            row["sampler_cpu"] = round(100 * (current - used) / dt, 3)
        print(json.dumps(row, separators=(",", ":")), flush=True)
        prev, cpu, used = now, cur, current


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]), *sys.argv[3:])

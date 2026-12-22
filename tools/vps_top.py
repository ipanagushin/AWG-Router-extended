"""One-second CPU attribution on Linux. No root needed with normal /proc visibility.

Print a short history when host CPU or steal spikes. Review process names before
sharing. No command lines, environment, file paths or network addresses are read.
"""
import argparse
from collections import deque
import datetime
import json
import os
from pathlib import Path
import time

PROC = Path("/proc")
HZ = os.sysconf("SC_CLK_TCK")


def snapshot():
    with (PROC / "stat").open() as f:
        cpu = [int(x) for x in f.readline().split()[1:9]]
        cores = sum(line.startswith("cpu") for line in f)
    procs = {}
    for entry in PROC.iterdir():
        if not entry.name.isdecimal() or int(entry.name) == os.getpid():
            continue
        try:
            head, tail = (entry / "stat").read_bytes().rsplit(b") ", 1)
            name = head.split(b"(", 1)[1].decode("utf-8", "replace")
            fields = tail.split()
            procs[int(entry.name), int(fields[19])] = (
                name, int(fields[11]) + int(fields[12]), int(fields[13]) + int(fields[14]))
        except (OSError, ValueError, IndexError):
            continue
    return cpu, cores, procs


def changes(old, new, dt):
    cpu, cores, procs = new
    d = [v - u for u, v in zip(old[0], cpu)]
    scale = 100 / max(sum(d), 1)
    busy = 100 - scale * (d[3] + d[4] + d[7])
    top, waited = [], []
    for key, (name, ticks, child) in procs.items():
        if key not in old[2]:
            continue
        for items, diff in ((top, ticks - old[2][key][1]), (waited, child - old[2][key][2])):
            if diff > 0:
                items.append((round(diff * 100 / (HZ * dt * cores), 2), name, key[0]))
    return dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds"),
                busy=round(busy, 2), steal=round(d[7] * scale, 2), softirq=round(d[6] * scale, 2),
                top=sorted(top, reverse=True)[:6], waited_children=sorted(waited, reverse=True)[:4])


def monitor(seconds, threshold):
    start = prev = time.monotonic()
    old = snapshot()
    history = deque(maxlen=5)
    tail = 0
    print(json.dumps({"seconds": seconds, "trigger_pct": threshold,
                      "fields": ["pct_of_host", "comm", "pid"], "time": "UTC"}), flush=True)
    while prev - start < seconds:
        time.sleep(max(0, prev + 1 - time.monotonic()))
        now = time.monotonic()
        new = snapshot()
        row = changes(old, new, now - prev)
        history.append(row)
        if row["busy"] >= threshold or row["steal"] >= 5:
            tail = 5
        if tail:
            while history:
                print(json.dumps(history.popleft()), flush=True)
            tail -= 1
        old, prev = new, now


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=3600)
    parser.add_argument("--threshold", type=float, default=50)
    args = parser.parse_args()
    if args.seconds < 1 or not 0 <= args.threshold <= 100:
        parser.error("seconds must be positive, threshold in 0..100")
    try:
        monitor(args.seconds, args.threshold)
    except KeyboardInterrupt:
        pass

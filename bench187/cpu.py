#!/usr/bin/env python3
"""Server CPU time per request for request heads of 2, 12 and 32 field lines, same host, balanced order.

usage: cpu.py BINARIES OUTPUT ROUNDS NAME=FILE...
"""
import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

from heads import COUNTS, fields

CLIENTS, REQUESTS, BATCH = 16, 2000, 100
SERVER_CPUS, CLIENT_CPUS = "0,1", "2,3"


def cpu_ns(pid):
    # The CPU clock of another process: every thread, user and system, in nanoseconds.
    return time.clock_gettime_ns((~pid << 3) | 2)


def main():
    root, output, rounds = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), int(sys.argv[3])
    arms = dict(item.split("=") for item in sys.argv[4:])
    output.mkdir(parents=True, exist_ok=True)
    for count in COUNTS:
        (output / f"fields-{count}").write_bytes(fields(count) or b"")
    servers = {}
    for name, file in arms.items():
        process = subprocess.Popen(["taskset", "-c", SERVER_CPUS, str(root / file)], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, env={"PATH": os.environ["PATH"], "GOMAXPROCS": "2"})
        servers[name] = process, int(process.stdout.readline().split()[1])

    def sample(name, count, requests=REQUESTS):
        process, port = servers[name]
        command = ["taskset", "-c", CLIENT_CPUS, str(root / "client"), "-port", str(port), "-clients", str(CLIENTS),
                   "-requests", str(requests), "-batch", str(BATCH)]
        file = output / f"fields-{count}"
        if file.stat().st_size:
            command += ["-fields", str(file)]
        before = cpu_ns(process.pid)
        done = subprocess.run(command, capture_output=True, check=True)
        used = cpu_ns(process.pid) - before
        report = json.loads(done.stdout)
        assert not report["errors"], report["errors"]
        latency = sorted(report["latency_ns"])
        total = CLIENTS * requests
        assert len(latency) == total
        return {"arm": name, "fields": count, "cpu_us": used / total / 1000, "rps": total / report["elapsed_ns"] * 1e9,
                "p50_us": latency[total // 2] / 1000, "p99_us": latency[total * 99 // 100] / 1000}

    samples = []
    for name in arms:
        for count in COUNTS:
            sample(name, count, 500)
    for index in range(rounds):
        order = list(arms) if index % 2 == 0 else list(arms)[::-1]
        # Every arm takes every place equally often.
        order = order[index // 2 % len(order):] + order[:index // 2 % len(order)]
        for count in COUNTS[index % 3:] + COUNTS[:index % 3]:
            for name in order:
                samples.append({"round": index, **sample(name, count)})
    for process, _ in servers.values():
        process.stdin.close()
        process.wait(timeout=30)
    model = next(line.split(":")[1].strip() for line in open("/proc/cpuinfo") if line.startswith("model name"))
    (output / "cpu.json").write_text(json.dumps({"model": model, "samples": samples}))
    first = next(iter(arms))
    print(f"### Server CPU per request, {model}, {rounds} rounds\n")
    print("| Fields | Server | CPU, µs | Paired change | Rounds lower | Requests/s | P50, µs | P99, µs |")
    print("| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for count in COUNTS:
        base = [s["cpu_us"] for s in samples if s["arm"] == first and s["fields"] == count]
        for name in arms:
            mine = [s for s in samples if s["arm"] == name and s["fields"] == count]
            middle = {key: statistics.median(s[key] for s in mine) for key in ("cpu_us", "rps", "p50_us", "p99_us")}
            ratios = [s["cpu_us"] / b - 1 for s, b in zip(mine, base)]
            print(f"| {count} | {name} | {middle['cpu_us']:.2f} | {statistics.median(ratios):+.1%} | "
                  f"{sum(r < 0 for r in ratios)}/{len(ratios)} | {middle['rps']:,.0f} | {middle['p50_us']:.0f} | {middle['p99_us']:.0f} |")


main()

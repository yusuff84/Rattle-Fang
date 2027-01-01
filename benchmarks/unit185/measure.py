#!/usr/bin/env python3
"""System calls, server CPU and delay of single stream units, for several servers on one host. See RULES.md.

usage: measure.py BINARIES OUTPUT CPU_ROUNDS DELAY_ROUNDS NAME=FILE...
"""
import hashlib
import json
import os
import re
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

SERVER_CPUS, CLIENT_CPUS = "0,1", {2, 3}
# Payload, bytes of one unit on the wire, units of a CPU sample.
KINDS = {"event": (32, 4 + 6 + 32 + 2 + 2, 20000), "k1": (1024, 5 + 1024 + 2, 20000), "k64": (65536, 7 + 65536 + 2, 2000)}
MODES = {"default": None, "quick": 1, "delayed": 0}
GAPS = {5000: 200, 50000: 60}


class Server:
    def __init__(self, file, trace=None):
        command = ["strace", "-f", "-c", "-o", str(trace)] if trace else []
        self.process = subprocess.Popen([*command, "taskset", "-c", SERVER_CPUS, str(file)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.port = int(self.process.stdout.readline().split()[1])

    def cpu_ns(self):
        # `taskset` replaces itself with the server, so this is the clock of the server's process.
        return time.clock_gettime_ns((~self.process.pid << 3) | 2)

    def stop(self):
        self.process.stdin.write(b"x")
        self.process.stdin.close()
        assert self.process.wait(timeout=30) == 0


def connect(port, kind, count, gap):
    sock = socket.create_connection(("127.0.0.1", port), timeout=30)
    sock.sendall(f"GET /{kind}?{count},{gap} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    return sock


def drain(port, kind, count):
    """Read a whole stream as fast as possible. Returns the time, the number of bytes and the hash of the body."""
    buffer, digest, total, head = bytearray(1 << 20), hashlib.blake2b(), 0, b""
    start = time.monotonic_ns()
    with connect(port, kind, count, 0) as sock:
        while size := sock.recv_into(buffer):
            digest.update(memoryview(buffer)[:size])
            total += size
            if len(head) < 256:
                head += bytes(buffer[:256])
    elapsed = time.monotonic_ns() - start
    body = total - head.index(b"\r\n\r\n") - 4
    assert body == count * KINDS[kind][1] + 5, (kind, body)
    return elapsed, digest.hexdigest()


def delays(port, kind, count, gap, mode):
    """For each unit, in microseconds: how late its last byte is, and how long after its first byte."""
    size = KINDS[kind][1]
    arrivals, data = [], bytearray()
    with connect(port, kind, count, gap) as sock:
        while True:
            if MODES[mode] is not None:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_QUICKACK, MODES[mode])
            part = sock.recv(1 << 20)
            now = time.monotonic_ns()
            if not part:
                break
            data += part
            arrivals.append((len(data), now))
    start = data.index(b"\r\n\r\n") + 4
    assert len(data) == start + (count + 1) * size + 5 and data.endswith(b"0\r\n\r\n")
    stamp = re.compile(rb"[0-9]{20}x")
    units, cursor = [], 0
    for index in range(count + 1):
        begin = start + index * size
        while arrivals[cursor][0] < begin + 1:
            cursor += 1
        first = arrivals[cursor][1]
        while arrivals[cursor][0] < begin + size:
            cursor += 1
        sent = int(stamp.search(data, begin, begin + size).group()[:20])
        units.append((sent, first, arrivals[cursor][1]))
    # Nothing is unacknowledged after 300 ms of silence, so the first byte of the first unit arrives at once.
    offset = units[0][1] - units[0][0]
    late = [(last - sent - offset) / 1000 for sent, _, last in units]
    spread = [(last - first) / 1000 for _, first, last in units]
    return {"late_us": late[1:], "spread_us": spread[1:], "first_late_us": late[0]}


def calls(file, output, name):
    result = {}
    for kind in KINDS:
        tables = []
        for count in (1000, 2000):
            trace = output / f"strace-{name}-{kind}-{count}.txt"
            server = Server(file, trace)
            drain(server.port, kind, count)
            server.stop()
            table = {}
            for line in trace.read_text().splitlines():
                columns = line.split()
                if len(columns) >= 5 and columns[0][0].isdigit() and columns[-1] != "total":
                    table[columns[-1]] = int(columns[3])
            tables.append(table)
        names = set(tables[0]) | set(tables[1])
        per_unit = {call: (tables[1].get(call, 0) - tables[0].get(call, 0)) / 1000 for call in names}
        result[kind] = {call: value for call, value in sorted(per_unit.items()) if abs(value) >= 0.005}
    return result


def percentile(values, share):
    return sorted(values)[min(len(values) - 1, int(len(values) * share))]


def main():
    root, output = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    cpu_rounds, delay_rounds = int(sys.argv[3]), int(sys.argv[4])
    arms = dict(item.split("=") for item in sys.argv[5:])
    output.mkdir(parents=True, exist_ok=True)
    os.sched_setaffinity(0, CLIENT_CPUS)
    model = next(line.split(":")[1].strip() for line in open("/proc/cpuinfo") if line.startswith("model name"))
    report = {"model": model, "kernel": os.uname().release, "calls": {}, "cpu": [], "delay": []}

    def save():
        (output / "report.json").write_text(json.dumps(report))

    print(f"## {model}, Linux {report['kernel']}\n\n### System calls per unit, fast reader\n")
    print("| Unit | Server | Calls | Which |\n| --- | --- | ---: | --- |")
    for name, file in arms.items():
        if name != "same":
            report["calls"][name] = calls(root / file, output, name)
    for kind in KINDS:
        for name, table in report["calls"].items():
            own = {call: n for call, n in table[kind].items()}
            print(f"| {kind} | {name} | {sum(own.values()):.2f} | {', '.join(f'{call} {n:.2f}' for call, n in own.items())} |")
    save()
    servers = {name: Server(root / file) for name, file in arms.items()}

    def order(index):
        names = list(arms) if index % 2 == 0 else list(arms)[::-1]
        turn = index // 2 % len(names)
        return names[turn:] + names[:turn]

    hashes = {}
    for index in range(-1, cpu_rounds):
        for kind in KINDS:
            for name in order(max(index, 0)):
                count = KINDS[kind][2]
                before = servers[name].cpu_ns()
                elapsed, digest = drain(servers[name].port, kind, count)
                used = servers[name].cpu_ns() - before
                assert hashes.setdefault(kind, digest) == digest, "different bytes on the wire"
                if index >= 0:
                    report["cpu"].append({"round": index, "arm": name, "kind": kind, "cpu_ns": used / count, "units_s": count / elapsed * 1e9})
    save()
    first = next(iter(arms))
    print(f"\n### Units in a row, {cpu_rounds} rounds, default client\n\nEvery server sent the same bytes.\n")
    print("| Unit | Server | CPU per unit, µs | Paired change | Rounds lower | Units/s | Paired change |\n| --- | --- | ---: | ---: | ---: | ---: | ---: |")
    for kind in KINDS:
        rows = {name: [s for s in report["cpu"] if s["arm"] == name and s["kind"] == kind] for name in arms}
        for name, mine in rows.items():
            change = {key: [s[key] / b[key] - 1 for s, b in zip(mine, rows[first])] for key in ("cpu_ns", "units_s")}
            print(f"| {kind} | {name} | {statistics.median(s['cpu_ns'] for s in mine) / 1000:.3f} | {statistics.median(change['cpu_ns']):+.1%} | "
                  f"{sum(c < 0 for c in change['cpu_ns'])}/{len(mine)} | {statistics.median(s['units_s'] for s in mine):,.0f} | {statistics.median(change['units_s']):+.1%} |")
    for index in range(delay_rounds):
        for gap, count in GAPS.items():
            for mode in MODES:
                for kind in KINDS:
                    for name in order(index):
                        report["delay"].append({"round": index, "arm": name, "kind": kind, "mode": mode, "gap_us": gap,
                                                **delays(servers[name].port, kind, count, gap, mode)})
        save()
    print(f"\n### Delay of single units in ms, {delay_rounds} rounds\n")
    print("`Late`: last byte after the producer's call. `Spread`: last byte after the first. `First`: the unit after 300 ms of silence.\n")
    print("| Gap, ms | Client | Unit | Server | Late P50 | Late P95 | Late P99 | Spread P50 | Spread P95 | First P50 |\n| ---: | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for gap in GAPS:
        for mode in MODES:
            for kind in KINDS:
                for name in arms:
                    mine = [s for s in report["delay"] if (s["arm"], s["kind"], s["mode"], s["gap_us"]) == (name, kind, mode, gap)]
                    late = [v for s in mine for v in s["late_us"]]
                    spread = [v for s in mine for v in s["spread_us"]]
                    cells = [percentile(late, 0.5), percentile(late, 0.95), percentile(late, 0.99), percentile(spread, 0.5),
                             percentile(spread, 0.95), statistics.median(s["first_late_us"] for s in mine)]
                    print(f"| {gap // 1000} | {mode} | {kind} | {name} | " + " | ".join(f"{v / 1000:.3f}" for v in cells) + " |")
    for server in servers.values():
        server.stop()


main()

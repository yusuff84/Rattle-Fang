#!/usr/bin/env python3
"""Attribute the server CPU time of a delayed answer to the threads that spend it.

All arms run at the same request rate and with the server and the client on different physical cores. Two copies
of each executable give the A/A control. The limits are fixed here, before any result is known.
"""

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time

# Isolated mode leaves out this directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run


CLIENTS, BATCH = 128, 16
SECONDS = 16
WARMUP_PER_CLIENT = 8
COPIES = 2
# Cell: requests per second, then the routes. The first route is the reference of the others.
CELLS = {
    "wait-20ms-1k": (1000, ("plain-timer", "completion-owned")),
    "wait-20ms-4k": (4000, ("plain-timer", "completion-owned")),
    "no-wait-1k": (1000, ("plain-ordinary", "completion-ordinary", "completion-ready")),
}
ROLES = ("main", "coordinator", "control", "workers")
WORKERS = 64
METRICS = ("cpu_us", "main_us", "coordinator_us", "control_us", "workers_us", "switches",
           "machine_us", "fast_p50_ms", "fast_p99_ms", "json_p50_ms", "json_p99_ms", "peak_rss_kib")
# The copies of one executable must agree: the interval contains zero and is at most this wide on each side.
COPY_HALF_WIDTH = 3.0
# Two-sided 95% quantiles of Student's t, from one degree of freedom on.
STUDENT = (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131)
TCP_COUNTERS = ("ListenOverflows", "ListenDrops", "TCPSynRetrans", "RetransSegs")


def placement(root=Path("/sys/devices/system/cpu")):
    """One physical core for the server and another one for the client, with both threads of each."""
    cores = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        topology = root / f"cpu{cpu}" / "topology"
        core = tuple(int((topology / name).read_text()) for name in ("physical_package_id", "core_id"))
        cores.setdefault(core, []).append(cpu)
    pairs = [cpus for cpus in cores.values() if len(cpus) == 2]
    if len(pairs) < 2:
        raise ValueError(f"need two physical cores with two threads each: {cores}")
    return pairs[0], pairs[1]


def schedule(repetitions):
    """Each repetition runs every arm once. Its order is rotated and then reversed, so that a drift cancels out."""
    names = list(CELLS)
    for repetition in range(repetitions):
        turn = repetition // 2
        for name in names[turn % len(names):] + names[:turn % len(names)]:
            arms = [(route, copy) for copy in range(COPIES) for route in CELLS[name][1]]
            arms = arms[turn % len(arms):] + arms[:turn % len(arms)]
            for route, copy in (reversed(arms) if repetition % 2 else arms):
                yield repetition, name, route, copy


def role_of(index, coordinated):
    if index == 0:
        return "main"
    if coordinated and index == 1:
        return "coordinator"
    return "control" if index == 1 + coordinated else "workers"


def threads(pid, route):
    """The CPU time and the context switches of each role. Thread numbers grow in the order of creation."""
    coordinated = route == "completion-owned"
    tasks = sorted(int(path.name) for path in Path(f"/proc/{pid}/task").iterdir())
    if len(tasks) != 2 + coordinated + WORKERS:
        raise ValueError(f"unexpected number of threads: {len(tasks)}")
    result = {role: {"cpu_ns": 0, "switches": 0} for role in ROLES}
    for index, task in enumerate(tasks):
        role = result[role_of(index, coordinated)]
        base = Path(f"/proc/{pid}/task/{task}")
        role["cpu_ns"] += int((base / "schedstat").read_text().split()[0])
        role["switches"] += sum(int(line.split()[1]) for line in (base / "status").read_text().splitlines()
                                if "voluntary_ctxt_switches" in line)
    return tasks, result


def machine_busy_ns(cpus):
    """Time in which the server CPUs were not idle, with interrupts, which belong to no thread."""
    total = 0
    for line in Path("/proc/stat").read_text().splitlines():
        fields = line.split()
        if fields[0] in {f"cpu{cpu}" for cpu in cpus}:
            user, nice, system, _, _, irq, softirq = map(int, fields[1:8])
            total += user + nice + system + irq + softirq
    return total * 10**9 // os.sysconf("SC_CLK_TCK")


def tcp_counters():
    values = {}
    for name in ("netstat", "snmp"):
        lines = Path(f"/proc/net/{name}").read_text().splitlines()
        for keys, numbers in zip(lines[::2], lines[1::2]):
            values.update(zip(keys.split()[1:], map(int, numbers.split()[1:])))
    return {name: values[name] for name in TCP_COUNTERS}


def memory(pid):
    """Resident memory by kind of mapping, while requests are in flight."""
    smaps = Path(f"/proc/{pid}/smaps").read_text()
    stacks = run.stack_mapping_residency(pid, smaps)
    kinds, kind = {"executable": 0, "heap": 0, "anonymous": 0, "file": 0, "main stack": 0}, None
    for line in smaps.splitlines():
        fields = line.split(maxsplit=5)
        if "-" in fields[0] and len(fields) >= 5 and len(fields[1]) == 4:
            name = fields[5] if len(fields) == 6 else ""
            kind = "heap" if name == "[heap]" else "main stack" if name == "[stack]" else \
                "file" if name and not name.startswith("[anon") else "anonymous"
            if kind == "file" and "x" in fields[1]:
                kind = "executable"
        elif fields[0] == "Rss:":
            kinds[kind] += int(fields[1])
    return {"rss_kib": kinds, "thread_stacks_kib": (stacks.get("rss_bytes") or 0) // 1024,
            "stack_coverage": stacks.get("coverage")}


def percentile(values, percent):
    return sorted(values)[math.ceil(len(values) * percent / 100) - 1] / 1e6


def client_command(client, cpus, port, clients, requests, batch, rate=None):
    command = ["taskset", "-c", ",".join(map(str, cpus)), str(client), "-workload", "mixed", "-port", str(port),
               "-clients", str(clients), "-requests", str(requests), "-batch", str(batch)]
    return command + (["-rate", str(rate)] if rate else [])


def request(command):
    done = subprocess.run(command, capture_output=True, text=True, timeout=120)
    if done.returncode or done.stderr:
        raise ValueError(f"client failed: {done.stderr[:500]} {done.stdout[:300]}")
    return json.loads(done.stdout)


class Running:
    """One server process, from its start to its clean end."""

    def __init__(self, binary, route, cpus, tracer=()):
        self.process = subprocess.Popen(["taskset", "-c", ",".join(map(str, cpus)), *tracer, str(binary), route],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        line = self.process.stdout.readline()
        if not line.startswith("READY "):
            raise ValueError(f"server did not start: {line!r} {self.process.stderr.read()[:500]}")
        self.port = int(line.split()[1])

    def __enter__(self):
        return self

    def __exit__(self, kind, *_):
        self.process.stdin.close()
        try:
            code = self.process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.process.kill()
            code = self.process.wait()
        if code and kind is None:
            raise ValueError(f"server ended with {code}: {self.process.stderr.read()[:500]}")


def warm(client, cpus, port):
    request(client_command(client, cpus, port, 1, 1, 1))
    request(client_command(client, cpus, port, CLIENTS, WARMUP_PER_CLIENT, BATCH))


def sample(binary, client, cpus, route, rate, seconds=SECONDS):
    server_cpus, client_cpus = cpus
    per_client = rate * seconds // CLIENTS
    count = per_client * CLIENTS
    with Running(binary, route, server_cpus) as server:
        pid = server.process.pid
        warm(client, client_cpus, server.port)
        tcp = tcp_counters()
        tasks, before = threads(pid, route)
        busy, switched = machine_busy_ns(server_cpus), time.monotonic()
        raw = request(client_command(client, client_cpus, server.port, CLIENTS, per_client, BATCH, rate))
        busy, elapsed = machine_busy_ns(server_cpus) - busy, time.monotonic() - switched
        same, after = threads(pid, route)
        load = run.rate_metrics(raw, rate, len(client_cpus))
        lost = {name: value - tcp[name] for name, value in tcp_counters().items()}
        peak = run.peak_rss(pid)["value"]
    if raw["errors"] or len(raw["latency_ns"]) != count or same != tasks:
        raise ValueError("incomplete sample")
    spent = {role: (after[role]["cpu_ns"] - before[role]["cpu_ns"]) / 1e3 / count for role in ROLES}
    result = {
        "cpu_us": sum(spent.values()), **{f"{role}_us": value for role, value in spent.items()},
        "switches": sum(after[role]["switches"] - before[role]["switches"] for role in ROLES) / count,
        "machine_us": busy / 1e3 / count, "peak_rss_kib": peak // 1024,
        **{f"{name}_p{percent}_ms": percentile(raw[field], percent)
           for name, field in (("fast", "fast_latency_ns"), ("json", "wait_latency_ns")) for percent in (50, 99)},
    }
    refused = list(load["client_limits"])
    if not load["rate_met"]:
        refused.append("rate")
    if any(lost.values()):
        refused.append(f"tcp {lost}")
    if "timer" in route or "owned" in route:
        waits = [latency - sum(others) for latency, *others in
                 zip(raw["latency_ns"], raw["blocked_ns"], raw["late_ns"], raw["dial_ns"])]
        early = sum(waits[i * per_client + j] < 19_000_000 for i in range(CLIENTS) for j in range(per_client) if (i + j) % 2)
        if early:
            refused.append(f"{early} early answers")
    return {"metrics": result, "refused": refused, "seconds": elapsed, "client_cpu_share": load["client_cpu_share"],
            "late_p99_ms": load["late_p99_ms"]}


def calls(binary, client, cpus, route, rate, output):
    """Count the system calls of a separate process. Its times are not used."""
    server_cpus, client_cpus = cpus
    table = output / f"strace-{route}-{rate}.txt"
    per_client = rate * 4 // CLIENTS
    with Running(binary, route, server_cpus, ("strace", "-f", "-qq", "-c", "-U", "calls,name", "-o", str(table))) as server:
        request(client_command(client, client_cpus, server.port, CLIENTS, per_client, BATCH, rate))
    counts = {}
    for line in table.read_text().splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0].isdigit() and fields[1] != "total":
            counts[fields[1]] = int(fields[0]) / (per_client * CLIENTS)
    return {name: round(value, 3) for name, value in counts.items() if value >= 0.005}


def resident(binary, client, cpus, route, rate):
    """Look at the mappings of a separate process before, during and after the load."""
    server_cpus, client_cpus = cpus
    with Running(binary, route, server_cpus) as server:
        pid = server.process.pid
        views = {"start": memory(pid)}
        warm(client, client_cpus, server.port)
        views["warm"] = memory(pid)
        load = subprocess.Popen(client_command(client, client_cpus, server.port, CLIENTS, rate * 8 // CLIENTS, BATCH, rate),
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        time.sleep(6)
        views["load"] = memory(pid)
        if load.wait(timeout=60):
            raise ValueError("client failed during the memory view")
        time.sleep(1)
        views["drained"] = memory(pid)
        views["peak_kib"] = run.peak_rss(pid)["value"] // 1024
    return views


def interval(values):
    """Mean and half width of the 95% interval."""
    if len(values) < 2:
        return {"mean": values[0], "half": None}
    return {"mean": statistics.mean(values),
            "half": STUDENT[len(values) - 2] * statistics.stdev(values) / math.sqrt(len(values))}


def compare(rows, repetitions, routes_of=None):
    """Paired differences per request, and the change in percent. A refused sample refuses its cell."""
    report = {}
    for name, (_, routes) in CELLS.items():
        found = {(row["repetition"], row["route"], row["copy"]): row for row in rows if row["cell"] == name}
        bad = [f"{key}: {row.get('error') or row['refused']}" for key, row in found.items() if row.get("error") or row["refused"]]
        if len(found) != repetitions * COPIES * len(routes):
            bad.append("missing samples")
        cell = {"refused": bad, "medians": {}, "copies": {}, "differences": {}}
        report[name] = cell
        usable = [key for key in found if not found[key].get("error")]
        for route in routes:
            taken = [found[key]["metrics"] for key in usable if key[1] == route]
            if taken:
                cell["medians"][route] = {metric: statistics.median(m[metric] for m in taken) for metric in METRICS}
        if bad:
            continue
        value = lambda repetition, route, copy, metric: found[repetition, route, copy]["metrics"][metric]
        mean = lambda repetition, route, metric: statistics.mean(value(repetition, route, copy, metric) for copy in range(COPIES))
        for route in routes:
            cell["copies"][route] = {metric: interval([
                100 * (value(r, route, 1, metric) / value(r, route, 0, metric) - 1) for r in range(repetitions)])
                for metric in ("cpu_us", "peak_rss_kib", "json_p99_ms", "fast_p99_ms")}
        for route in routes[1:]:
            pairs = {metric: [(mean(r, route, metric), mean(r, routes[0], metric)) for r in range(repetitions)] for metric in METRICS}
            cell["differences"][route] = {metric: {
                "absolute": interval([a - b for a, b in values]),
                "percent": interval([100 * (a / b - 1) for a, b in values]) if all(b for _, b in values) else None,
            } for metric, values in pairs.items()}
        cell["copies_agree"] = all(copy["cpu_us"]["half"] is not None and copy["cpu_us"]["half"] <= COPY_HALF_WIDTH
                                   and abs(copy["cpu_us"]["mean"]) <= copy["cpu_us"]["half"] for copy in cell["copies"].values())
    return report


def show(entry, digits=3):
    if entry is None:
        return "n/a"
    return f"{entry['mean']:+.{digits}f}" + (f" ± {entry['half']:.{digits}f}" if entry["half"] is not None else "")


def text(report):
    lines = []
    for name, cell in report["cells"].items():
        lines += [f"\n## {name}", f"refused: {cell['refused'] or 'none'}; copies agree: {cell.get('copies_agree')}"]
        lines += ["", "| Metric | " + " | ".join(cell["medians"]) + " |", "|---|" + "---:|" * len(cell["medians"])]
        lines += [f"| {metric} | " + " | ".join(f"{m[metric]:.3f}" for m in cell["medians"].values()) + " |" for metric in METRICS]
        for route, copies in cell["copies"].items():
            lines.append(f"A/A {route}: " + ", ".join(f"{metric} {show(entry, 2)}%" for metric, entry in copies.items()))
        for route, metrics in cell["differences"].items():
            lines += ["", f"{route} against {CELLS[name][1][0]}:"]
            lines += [f"  {metric}: {show(both['absolute'])} ({show(both['percent'], 2)}%)" for metric, both in metrics.items()]
    for title in ("calls", "memory"):
        lines += [f"\n## {title}"] + [f"{key}: {json.dumps(value)}" for key, value in report[title].items()]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--server", type=Path, required=True)
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, required=True)
    options = parser.parse_args()
    cpus = placement()
    copies = []
    for copy in range(COPIES):
        copies.append(options.output / f"server-{copy}")
        shutil.copy(options.server, copies[-1])
    rows, started = [], time.monotonic()
    for repetition, name, route, copy in schedule(options.repetitions):
        row = {"repetition": repetition, "cell": name, "route": route, "copy": copy}
        try:
            row.update(sample(copies[copy], options.client, cpus, route, CELLS[name][0]))
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            row.update(error=str(error))
        rows.append(row)
        print(json.dumps(row), flush=True)
    report = {"cpus": cpus, "seconds": time.monotonic() - started, "calls": {}, "memory": {},
              "cells": compare(rows, options.repetitions)}
    for name, (rate, routes) in CELLS.items():
        for route in routes:
            report["calls"][f"{name} {route}"] = calls(copies[0], options.client, cpus, route, rate, options.output)
            report["memory"][f"{name} {route}"] = resident(copies[0], options.client, cpus, route, rate)
    (options.output / "report.json").write_text(json.dumps({**report, "rows": rows}, indent=1))
    print(text(report))
    if any(cell["refused"] for cell in report["cells"].values()):
        sys.exit("a cell was refused")


if __name__ == "__main__":
    main()

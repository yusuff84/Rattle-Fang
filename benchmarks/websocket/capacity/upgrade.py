#!/usr/bin/env python3
"""Measure bursts of WebSocket upgrades while the client, the server, both or neither start with a large descriptor table."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import run  # noqa: E402

ARMS = ("fang", "same", "axum", "gin")
TABLES = ("neither", "client", "server", "both")  # Which process starts with a table of SIZE entries.
SIZE = 4096
BURSTS = 3  # The first one meets new tables. The others are the control: both processes have grown by then.


def rank(values, percent):
    return sorted(values)[math.ceil(len(values) * percent / 100) - 1]


def sample(arm, table, sessions, server_cpus, client_cpus, binaries, output):
    """Run one fresh process pair and return the report of the client."""
    output.mkdir()
    env = {**os.environ, "GOMAXPROCS": str(len(server_cpus)), "TOKIO_WORKER_THREADS": str(len(server_cpus))}
    stdout, report = output / "server.stdout.log", output / "report.json"
    sizes = {name: str(SIZE if table in (name, "both") else 0) for name in ("client", "server")}
    with stdout.open("wb") as out, (output / "server.stderr.log").open("wb") as log:
        server = subprocess.Popen(["taskset", "-c", run.affinity_string(server_cpus), str(binaries["presize"]), sizes["server"], str(binaries[arm])],
                                  stdout=out, stderr=log, stdin=subprocess.PIPE, env=env)
    try:
        port = run.wait_ready(server, stdout)
        env["GOMAXPROCS"] = str(len(client_cpus))
        done = subprocess.run(["taskset", "-c", run.affinity_string(client_cpus), str(binaries["presize"]), sizes["client"], str(binaries["client"]),
                               "-port", str(port), "-pid", str(server.pid), "-clients", str(sessions), "-ticks", "100",
                               "-server-cpus", str(len(server_cpus)), "-client-cpus", str(len(client_cpus)),
                               "-output", str(report), "-ready", str(output / "ready"), "-bursts", str(BURSTS)],
                              capture_output=True, text=True, timeout=60, env=env)
        if done.returncode:
            raise RuntimeError(f"client failed: {done.stderr.strip()}")
        return json.loads(report.read_text())
    finally:
        server.stdin.close()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def reduce(burst, server_cpus, client_cpus):
    row = {"rate": len(burst["LatencyNS"]) / burst["WallNS"] * 1e9, "wall_ms": burst["WallNS"] / 1e6,
           "slow_share": sum(value > 3e6 for value in burst["LatencyNS"]) / len(burst["LatencyNS"])}
    answer = [total - dial for total, dial in zip(burst["LatencyNS"], burst["DialNS"], strict=True)]
    for name, values in (("total", burst["LatencyNS"]), ("dial", burst["DialNS"]), ("answer", answer)):
        for percent in (50, 95, 99):
            row[f"{name}_p{percent}"] = rank(values, percent) / 1e3
    for name, cpus in (("server", server_cpus), ("client", client_cpus)):
        before, after = burst[name.title() + "Before"], burst[name.title() + "After"]
        row[f"{name}_cpu"] = (after["RunNS"] - before["RunNS"]) / burst["WallNS"] / len(cpus)
        row[f"{name}_us"] = (after["RunNS"] - before["RunNS"]) / 1e3 / len(burst["LatencyNS"])
        row[f"{name}_wait_us"] = (after["WaitNS"] - before["WaitNS"]) / 1e3 / len(burst["LatencyNS"])
        row[f"{name}_table_before"], row[f"{name}_table_after"] = before["FDSize"], after["FDSize"]
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (*ARMS, "client", "presize", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=8)
    options = parser.parse_args()
    binaries = {name: getattr(options, name).resolve() for name in (*ARMS, "client", "presize")}
    policy = run.placement(sorted(os.sched_getaffinity(0)))
    options.output.mkdir(parents=True)
    metadata = {
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "cpu_model": next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                          if line.startswith("model name")),
        "kernel": os.uname().release, "repetitions": options.repetitions, "table": SIZE,
        "binaries_sha256": {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in binaries.items()},
    }
    rows, failures = [], []
    cells = [(arm, table) for table in TABLES for arm in ARMS]
    with (options.output / "bursts.jsonl").open("w") as raw:
        for repetition in range(options.repetitions):
            for budget, (server_cpus, client_cpus) in policy.items():
                for sessions in run.CLIENTS:
                    # Every cell takes every place in the order once in 16 repetitions, and both directions are used.
                    turn = (repetition * 5 + run.CLIENTS.index(sessions)) % len(cells)
                    order = cells[turn:] + cells[:turn]
                    for arm, table in order[::-1] if repetition % 2 else order:
                        name = f"{budget}-{sessions}-{table}-{repetition}-{arm}"
                        identity = {"budget": budget, "sessions": sessions, "table": table, "arm": arm, "repetition": repetition}
                        try:
                            report = sample(arm, table, sessions, server_cpus, client_cpus, binaries, options.output / name)
                        except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
                            failures.append(f"{name}: {type(error).__name__} {error}")
                            print(failures[-1], flush=True)
                            continue
                        for number, burst in enumerate(report["Bursts"]):
                            raw.write(json.dumps({**identity, "burst": number, **burst}) + "\n")
                            rows.append({**identity, "burst": number, **reduce(burst, server_cpus, client_cpus)})
            (options.output / "rows.json").write_text(json.dumps({"metadata": metadata, "failures": failures, "rows": rows}) + "\n")
    text = summary(metadata, rows, failures)
    print(text)
    (options.output / "summary.md").write_text(text)
    return 1 if failures else 0


def summary(metadata, rows, failures):
    columns = ("rate", "wall_ms", "slow_share", "total_p50", "total_p95", "total_p99", "dial_p99", "answer_p99", "server_cpu", "client_cpu",
               "server_us", "client_us", "server_wait_us", "client_wait_us",
               "server_table_before", "server_table_after", "client_table_before", "client_table_after")
    lines = ["# WebSocket upgrades", "", f"{metadata['cpu_model']}, kernel {metadata['kernel']}. Medians over {metadata['repetitions']} fresh process pairs, "
             "times in µs. The table column names the process that starts with a large descriptor table.", "",
             "| budget | sessions | burst | table | server | " + " | ".join(columns) + " |", "|" + " --- |" * (len(columns) + 5)]
    cells = {}
    for row in rows:
        cells.setdefault((row["budget"], row["sessions"], "first" if row["burst"] == 0 else "later", TABLES.index(row["table"]), ARMS.index(row["arm"])), []).append(row)
    for (budget, sessions, burst, table, arm), found in sorted(cells.items()):
        values = [statistics.median(row[column] for row in found) for column in columns]
        lines.append(f"| {budget} | {sessions} | {burst} | {TABLES[table]} | {ARMS[arm]} | " + " | ".join(
            f"{value:.0%}" if column.endswith(("_cpu", "_share")) else f"{value:.0f}" if value >= 100 else f"{value:.1f}"
            for column, value in zip(columns, values, strict=True)) + " |")
    return "\n".join([*lines, "", *(f"Failed: {failure}" for failure in failures)]) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())

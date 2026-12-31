#!/usr/bin/env python3
"""Compare message latency on four shared CPUs with both clients, and find the step in which a slow message waits."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]
import compare  # noqa: E402
import run  # noqa: E402

ARMS = ("fang", "same", "axum")
STEPS = ("deliver", "wait_server", "process", "return", "wait_client")
FRAMES = {"70": "text and binary", "22": "ping"}
# The same servers at nice 10. The scheduler then prefers the client, so a gap that comes from waiting for a CPU in the client must shrink.
BEHIND = {"fang behind": "fang", "axum behind": "axum"}
TRACER = Path(__file__).resolve().parent / "traced.sh"


def steps(path):
    """Read the maps of one trace: per frame, the mean time of each step for all and for the slowest 1% of the messages."""
    maps = {}
    for line in path.read_text().splitlines():
        record = json.loads(line)
        if record["type"] in ("map", "hist"):
            for name, value in record["data"].items():
                maps[name.lstrip("@")] = value
    found = {}
    for size, frame in FRAMES.items():
        count = {int(key.split(",")[1]): value for key, value in maps.get("n", {}).items() if key.split(",")[0] == size}
        total = sum(count.values())
        if not total:
            continue
        slow, seen = [], 0
        for bucket in sorted(count, reverse=True):
            slow.append(bucket)
            seen += count[bucket]
            if seen >= total / 100:
                break
        row = {"messages": total, "slow_messages": seen, "slow_share": seen / total,
               "unordered": maps.get("unordered", {}).get(size, 0) if isinstance(maps.get("unordered", {}), dict) else 0}
        for step in STEPS:
            sums = {int(key.split(",")[1]): value for key, value in maps[step].items() if key.split(",")[0] == size}
            row[step] = sum(sums.values()) / total / 1e3
            row["slow_" + step] = sum(sums.get(bucket, 0) for bucket in slow) / seen / 1e3
        for name in ("total", "server", "wait_server", "wait_client"):
            buckets = maps[name + "_hist"][size]
            for percent in (50, 95, 99):
                rank, passed = total * percent / 100, 0
                for bucket in buckets:
                    passed += bucket["count"]
                    if passed >= rank:
                        row[f"{name}_p{percent}"] = bucket.get("max", bucket.get("min", 0)) / 1e3
                        break
        found[frame] = row
    return found


def go_rows(row):
    for phase in row["Metrics"]["Phases"]:
        if phase["Name"] in compare.CLOSED:
            yield phase["Name"], {"rate": phase["RPS"], "p50": phase["P50NS"] / 1e3, "p95": phase["P95NS"] / 1e3, "p99": phase["P99NS"] / 1e3,
                                  "server_cpu": phase["ServerCPUFraction"], "client_cpu": phase["ClientCPUFraction"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("fang", "same", "axum", "native", "client", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--warm", type=int, default=300)
    parser.add_argument("--measure", type=int, default=1500)
    parser.add_argument("--rates", type=int, nargs="*", default=[80000, 120000, 160000])
    options = parser.parse_args()
    binaries = {name: getattr(options, name).resolve() for name in (*ARMS, "native", "client")}
    cpus = sorted(os.sched_getaffinity(0))
    if len(cpus) != 4:
        raise RuntimeError("this comparison needs four CPUs")
    ticks = os.sysconf("SC_CLK_TCK")
    backlog = min(4096, int(Path("/proc/sys/net/core/somaxconn").read_text()))
    options.output.mkdir(parents=True)
    hashes = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in binaries.items()}
    for behind, arm in BEHIND.items():
        script = options.output.resolve() / (behind.replace(" ", "-") + ".sh")
        script.write_text(f"#!/bin/sh\nexec nice -n 10 '{binaries[arm]}'\n")
        script.chmod(0o755)
        binaries[behind] = script
    metadata = {
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "cpu_model": next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                          if line.startswith("model name")),
        "kernel": os.uname().release, "bpftrace": subprocess.check_output(["bpftrace", "--version"], text=True).strip(),
        "binaries_sha256": hashes,
        "warm_ms": options.warm, "measure_ms": options.measure, "rates": options.rates, "repetitions": options.repetitions,
    }
    rows, traces, failures = [], [], []

    def native(name, arm, sessions, repetition, phases, traced):
        chosen = {**binaries, "native": TRACER} if traced else binaries
        for phase in compare.native(arm, sessions, cpus, cpus, chosen, options.output / name, options, phases):
            load = phase["kind"] + (f" at {phase['offered']}/s" if phase["offered"] else "")
            rows.append({"client": "native", "traced": traced, "load": load, "sessions": sessions, "arm": arm, "repetition": repetition,
                         **compare.reduce(phase, 4, 4)})
            with (options.output / "native.jsonl").open("a") as raw:
                raw.write(json.dumps({**phase, "arm": arm, "sessions": sessions, "repetition": repetition, "traced": traced}) + "\n")

    def go(name, arm, sessions, repetition, traced):
        identity = {"Framework": arm, "Budget": "shared", "Repetition": repetition, "Sessions": sessions,
                    "RequestedServerCPUs": cpus, "RequestedClientCPUs": cpus}
        chosen = {**binaries, "client": TRACER} if traced else binaries
        row = run.sample(identity, options.output / name, chosen, ticks, backlog)
        (options.output / name / "sample.json").write_text(json.dumps(row) + "\n")
        if row["Status"] != "passed":
            raise RuntimeError(row["Error"])
        for load, values in go_rows(row):
            rows.append({"client": "Go", "traced": traced, "load": load, "sessions": sessions, "arm": arm, "repetition": repetition, **values})

    for repetition in range(options.repetitions):
        for sessions in run.CLIENTS:
            turn = (repetition + run.CLIENTS.index(sessions)) % len(ARMS)
            order = ARMS[turn:] + ARMS[:turn]
            if repetition // len(ARMS) % 2:
                order = order[::-1]
            closed = list(compare.CLOSED)
            schedule = [(client, arm, False) for client in ("native", "go") for arm in order]
            schedule += [("go", arm, False) for arm in list(BEHIND)[::1 if repetition % 2 == 0 else -1]]
            schedule += [(client, arm, True) for client in ("native", "go") for arm in order]
            for client, arm, traced in schedule:
                name = f"{client}{'-traced' if traced else ''}-{sessions}-{repetition}-{arm.replace(' ', '-')}"
                os.environ["TRACED_CLIENT"] = str(binaries["native" if client == "native" else "client"])
                os.environ["TRACE_FILE"] = str((options.output / f"{name}.stages.json").resolve())
                try:
                    if client == "native":
                        native(name, arm, sessions, repetition, closed if traced else closed + [f"text:{rate}" for rate in options.rates], traced)
                    else:
                        go(name, arm, sessions, repetition, traced)
                    if traced:
                        for frame, row in steps(Path(os.environ["TRACE_FILE"])).items():
                            traces.append({"client": client if client == "native" else "Go", "sessions": sessions, "arm": arm,
                                           "repetition": repetition, "frame": frame, **row})
                except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
                    failures.append(f"{name}: {type(error).__name__} {error}")
                    print(failures[-1], flush=True)
            # Keep what is finished if a later sample stops the job.
            (options.output / "rows.json").write_text(json.dumps(
                {"metadata": metadata, "failures": failures, "rows": rows, "traces": traces}) + "\n")
    print(summary(metadata, rows, traces, failures))
    (options.output / "summary.md").write_text(summary(metadata, rows, traces, failures))
    return 1 if failures else 0


def table(title, keys, columns, rows):
    cells = {}
    for row in rows:
        cells.setdefault(tuple(row[key] for key in keys), []).append(row)
    lines = ["", f"## {title}", "", "| " + " | ".join(keys) + " | samples | " + " | ".join(columns) + " |", "|" + " --- |" * (len(keys) + 1 + len(columns))]
    for key, found in sorted(cells.items()):
        values = []
        for column in columns:
            numbers = [row[column] for row in found if row.get(column) is not None]
            value = statistics.median(numbers) if numbers else None
            values.append("n/a" if value is None else f"{value:.1%}" if column.endswith(("_cpu", "_share")) else f"{value:.0f}" if value >= 100 else f"{value:.2f}")
        lines.append("| " + " | ".join(map(str, key)) + f" | {len(found)} | " + " | ".join(values) + " |")
    return lines


def summary(metadata, rows, traces, failures):
    lines = ["# Message latency on four shared CPUs", "", f"{metadata['cpu_model']}, kernel {metadata['kernel']}, {metadata['bpftrace']}. Medians, times in µs."]
    lines += table("Latency", ("client", "traced", "load", "sessions", "arm"),
                   ("rate", "p50", "p95", "p99", "server_cpu", "client_cpu", "server_wait_us", "client_wait_us", "server_forced"), rows)
    lines += table("Steps of all messages", ("client", "frame", "sessions", "arm"),
                   ("messages", "unordered", *STEPS, "total_p99", "server_p99", "wait_server_p99", "wait_client_p99"), traces)
    lines += table("Steps of the slowest messages, at least 1%", ("client", "frame", "sessions", "arm"),
                   ("slow_share", *("slow_" + step for step in STEPS)), traces)
    lines += ["", *(f"Failed: {failure}" for failure in failures)]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Measure HTTP alone, next to idle WebSocket sessions and next to a constant message rate, and the messages without HTTP."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare import ARMS, native, run  # noqa: E402

CONNECTIONS = 16        # As in the matched comparison.
HTTP = {"close": f"/1x{CONNECTIONS}", "keep": f"/100x{CONNECTIONS}"}
FEW = 64                # Active sessions among the largest number of open ones.


def phases(sessions, rate, extra, offered):
    """Return the name and the client phase of every load at this number of sessions."""
    if not sessions:
        loads = {("none", http): "idle" + word for http, word in HTTP.items()}
    else:
        loads = {("idle", http): "idle" + word for http, word in HTTP.items()}
        loads |= {("active", http): f"text:{rate}{word}" for http, word in {**HTTP, "off": ""}.items()}
        if sessions > FEW * 4:
            loads |= {("few", http): f"text:{rate}@{FEW}{word}" for http, word in {**HTTP, "off": ""}.items()}
    # A constant HTTP rate that leaves the client idle time, so the server decides the latency.
    for kind in ("none",) if not sessions else ("idle", "active"):
        loads |= {(kind, http + "@"): loads[kind, http] + f"@{offered[http]}" for http in HTTP}
    # More client work for each answer lowers the HTTP rate only if the client limits it.
    if sessions in (0, FEW * 4):
        kind = "none" if not sessions else "active"
        loads |= {(kind, http + "+"): loads[kind, http] + f"+{extra[http]}" for http in HTTP}
    return loads


def reduce(phase, server_cpus, client_cpus):
    row = {"rss_mib": phase["server"]["rss_kib"] / 1024}
    for name, cpus in (("server", server_cpus), ("client", client_cpus)):
        usage = phase[name]
        row[f"{name}_cpu"] = usage["run_ns"] / usage["window_ns"] / cpus
        row[f"{name}_wait"] = usage["wait_ns"] / usage["window_ns"] / cpus
        row[f"{name}_switches"] = (usage["voluntary"] + usage["forced"]) / usage["window_ns"] * 1e9
    seconds = phase["measure_ns"] / 1e9
    if "http" in phase:
        http = phase["http"]
        row["http_rate"] = http["completed"] / seconds
        row["http_us"] = phase["server"]["run_ns"] / 1e3 / http["completed"]
        row["http_client_us"] = http["run_ns"] / 1e3 / http["completed"]
        if http["offered"]:
            row["http_missed"] = http["missed"] / (http["latency"]["count"] + http["missed"])
            row["http_late_p99"] = http["late"]["p99_ns"] / 1e3
        row |= {f"http_{name}": http["latency"][f"{name}_ns"] / 1e3 for name in ("p50", "p95", "p99", "p999")}
    if phase["offered"]:
        due = phase["latency"]["count"] + phase["missed"]
        row["message_rate"] = phase["completed"] / seconds
        row["missed"] = phase["missed"] / due
        row |= {f"message_{name}": phase["latency"][f"{name}_ns"] / 1e3 for name in ("p50", "p95", "p99", "p999")}
        row["late_p99"] = phase["late"]["p99_ns"] / 1e3
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (*ARMS, "native", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=8)
    parser.add_argument("--warm", type=int, default=300)
    parser.add_argument("--measure", type=int, default=1000)
    parser.add_argument("--rate", type=int, default=40000)
    parser.add_argument("--extra", type=int, nargs=2, default=[2000, 1000], help="added client ns for each answer: close, keep")
    parser.add_argument("--offered", type=int, nargs=2, default=[10000, 40000], help="constant HTTP rates: close, keep")
    options = parser.parse_args()
    binaries = {name: getattr(options, name).resolve() for name in (*ARMS, "native")}
    extra = dict(zip(HTTP, options.extra))
    offered = dict(zip(HTTP, options.offered))
    policy = run.placement(sorted(os.sched_getaffinity(0)))
    # One CPU for the server leaves the client idle time even at the highest HTTP rate.
    server_cpus, client_cpus = policy["split_2_2"]
    policy = {**policy, "split_1_2": (server_cpus[:1], client_cpus)}
    options.output.mkdir(parents=True)
    metadata = {
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "cpu_model": next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines() if line.startswith("model name")),
        "kernel": os.uname().release, "placement": policy, "repetitions": options.repetitions, "rate": options.rate, "extra": extra, "offered": offered,
        "warm_ms": options.warm, "measure_ms": options.measure,
        "binaries_sha256": {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in binaries.items()},
    }
    rows, failures = [], []
    counts = (0, *run.CLIENTS)
    with (options.output / "native.jsonl").open("w") as raw:
        for repetition in range(options.repetitions):
            for budget, (server_cpus, client_cpus) in policy.items():
                for sessions in counts if budget != "split_1_2" else (0, FEW * 4):
                    turn = (repetition + counts.index(sessions)) % len(ARMS)
                    order = ARMS[turn:] + ARMS[:turn]
                    loads = list(phases(sessions, options.rate, extra, offered).items())
                    # Every server gets the loads in the same order within a repetition, and another one in the next.
                    if budget == "split_1_2":
                        loads = [load for load in loads if load[0][0] != "idle" or not load[0][1].endswith("@")]
                    first = repetition * 3 % len(loads)
                    loads = loads[first:] + loads[:first]
                    for arm in order[::-1] if repetition % 2 else order:
                        name = f"{budget}-{sessions}-{repetition}-{arm}"
                        try:
                            found = native(arm, sessions, server_cpus, client_cpus, binaries, options.output / name, options, [word for _, word in loads])
                            if len(found) != len(loads):
                                raise RuntimeError("a phase is missing")
                        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                            failures.append(f"{name}: {error}")
                            print(failures[-1], flush=True)
                            continue
                        for ((kind, http), _), phase in zip(loads, found):
                            identity = {"budget": budget, "sessions": sessions, "messages": kind, "http": http, "arm": arm, "repetition": repetition}
                            raw.write(json.dumps({**phase, **identity, "http_load": phase.get("http")}) + "\n")
                            rows.append({**identity, **reduce(phase, len(server_cpus), len(client_cpus))})
            (options.output / "rows.json").write_text(json.dumps({"metadata": metadata, "failures": failures, "rows": rows}) + "\n")
    text = summary(metadata, rows, failures)
    print(text)
    (options.output / "summary.md").write_text(text)
    return 1 if failures else 0


COLUMNS = (("HTTP/s", "http_rate", ".0f"), ("HTTP P50 µs", "http_p50", ".0f"), ("P95", "http_p95", ".0f"), ("P99", "http_p99", ".0f"),
           ("HTTP missed", "http_missed", ".2%"), ("HTTP late P99", "http_late_p99", ".0f"), ("messages/s", "message_rate", ".0f"), ("message P50 µs", "message_p50", ".0f"), ("P95", "message_p95", ".0f"), ("P99", "message_p99", ".0f"),
           ("missed", "missed", ".2%"), ("late P99 µs", "late_p99", ".0f"), ("server CPU", "server_cpu", ".0%"), ("client CPU", "client_cpu", ".0%"),
           ("server queue", "server_wait", ".2f"), ("server µs/request", "http_us", ".1f"), ("HTTP client µs/request", "http_client_us", ".1f"),
           ("server switches/s", "server_switches", ".0f"), ("RSS MiB", "rss_mib", ".1f"))


def summary(metadata, rows, failures):
    lines = ["# HTTP next to WebSocket", "", f"{metadata['cpu_model']}, kernel {metadata['kernel']}, medians of {metadata['repetitions']} fresh processes, "
             f"{metadata['rate']} messages/s where sessions are active.", "",
             "| CPUs | sessions | messages | HTTP | server | " + " | ".join(title for title, _, _ in COLUMNS) + " |", "|" + " --- |" * (len(COLUMNS) + 5)]
    cells = {}
    for row in rows:
        cells.setdefault((row["budget"], row["http"], row["sessions"], row["messages"], ARMS.index(row["arm"])), []).append(row)
    for (budget, http, sessions, kind, arm), found in sorted(cells.items()):
        values = [format(statistics.median(row[key] for row in found), form) if key in found[0] else "" for _, key, form in COLUMNS]
        lines.append(f"| {budget} | {sessions} | {kind} | {http} | {ARMS[arm]} | " + " | ".join(values) + " |")
    return "\n".join([*lines, "", *(f"Failed: {failure}" for failure in failures)]) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())

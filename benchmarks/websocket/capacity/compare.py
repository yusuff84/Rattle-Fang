#!/usr/bin/env python3
"""Find out whether the WebSocket load client or the server limits the matched comparison."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import run  # noqa: E402

ARMS = ("fang", "same", "axum", "gin")
CLOSED = ("text", "binary", "ping")
EXTRA_NS = 300  # Added client CPU time per reply: it lowers the rate only if the client is the limit.


def native(arm, sessions, server_cpus, client_cpus, binaries, output, options, phases=None):
    """Run every phase of the native client against one fresh server process."""
    output.mkdir()
    env = {**os.environ, "GOMAXPROCS": str(len(server_cpus)), "TOKIO_WORKER_THREADS": str(len(server_cpus))}
    stdout = output / "server.stdout.log"
    with stdout.open("wb") as out, (output / "server.stderr.log").open("wb") as log:
        server = subprocess.Popen(["taskset", "-c", run.affinity_string(server_cpus), str(binaries[arm])],
                                  stdout=out, stderr=log, stdin=subprocess.PIPE, env=env)
    try:
        port = run.wait_ready(server, stdout)
        phases = phases or [*CLOSED, f"text+{EXTRA_NS}", *(f"text:{rate}" for rate in options.rates)]
        done = subprocess.run(["taskset", "-c", run.affinity_string(client_cpus), str(binaries["native"]), str(port), str(server.pid),
                               str(sessions), str(len(client_cpus)), str(options.warm), str(options.measure), *phases],
                              capture_output=True, text=True, timeout=120)
        mask = Path(f"/proc/{server.pid}/status").read_text().split("Cpus_allowed_list:")[1].split()[0]
        if run.parse_affinity(mask) != set(server_cpus):
            raise RuntimeError(f"unexpected server mask {mask}")
        if done.returncode:
            raise RuntimeError(f"client failed: {done.stderr.strip()}")
        return [json.loads(line) for line in done.stdout.splitlines()]
    finally:
        server.stdin.close()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def reduce(phase, server_cpus, client_cpus):
    """Return the numbers of one phase that the tables use."""
    completed = phase["completed"]
    server, client = phase["server"], phase["client"]
    row = {"rate": completed / (phase["measure_ns"] / 1e9), "missed": phase["missed"], "waited": phase["waited"]}
    for name, usage, cpus in (("server", server, server_cpus), ("client", client, client_cpus)):
        row[f"{name}_cpu"] = usage["run_ns"] / usage["window_ns"] / cpus
        row[f"{name}_us"] = usage["run_ns"] / 1e3 / completed
        row[f"{name}_wait_us"] = usage["wait_ns"] / 1e3 / completed
        row[f"{name}_switches"] = (usage["voluntary"] + usage["forced"]) / completed
        row[f"{name}_forced"] = usage["forced"] / completed
    for name in ("p50", "p95", "p99", "p999"):
        row[name] = phase["latency"][f"{name}_ns"] / 1e3
    row["late_p99"] = phase["late"]["p99_ns"] / 1e3
    row["rss_mib"] = server["rss_kib"] / 1024
    return row


COLUMNS = (("ops/s", "rate", ".0f"), ("P50 µs", "p50", ".0f"), ("P95 µs", "p95", ".0f"), ("P99 µs", "p99", ".0f"),
           ("P99.9 µs", "p999", ".0f"), ("server CPU", "server_cpu", ".1%"), ("client CPU", "client_cpu", ".1%"),
           ("server µs/op", "server_us", ".2f"), ("client µs/op", "client_us", ".2f"),
           ("server queue µs/op", "server_wait_us", ".2f"), ("client queue µs/op", "client_wait_us", ".2f"),
           ("server switches/op", "server_switches", ".3f"), ("server forced/op", "server_forced", ".4f"),
           ("late P99 µs", "late_p99", ".0f"), ("missed", "missed", ".0f"), ("RSS MiB", "rss_mib", ".1f"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("fang", "same", "axum", "gin", "native", "client", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=4)
    parser.add_argument("--warm", type=int, default=300)
    parser.add_argument("--measure", type=int, default=1500)
    parser.add_argument("--rates", type=int, nargs="*", default=[40000, 80000, 120000, 160000])
    parser.add_argument("--budgets", nargs="*", default=["split_2_2"])
    options = parser.parse_args()
    binaries = {name: getattr(options, name).resolve() for name in (*ARMS, "native", "client")}
    policy = run.placement(sorted(os.sched_getaffinity(0)))
    ticks = os.sysconf("SC_CLK_TCK")
    backlog = min(4096, int(Path("/proc/sys/net/core/somaxconn").read_text()))
    options.output.mkdir(parents=True)
    siblings = {cpu.name: (cpu / "topology/thread_siblings_list").read_text().strip()
                for cpu in sorted(Path("/sys/devices/system/cpu").glob("cpu[0-9]*"))}
    metadata = {
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "cpu_model": next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                          if line.startswith("model name")),
        "kernel": os.uname().release, "thread_siblings": siblings, "placement": policy,
        "binaries_sha256": {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in binaries.items()},
        "warm_ms": options.warm, "measure_ms": options.measure, "rates": options.rates, "repetitions": options.repetitions,
    }
    (options.output / "metadata.json").write_text(json.dumps(metadata, indent=1) + "\n")
    cells, failures = {}, []
    with (options.output / "native.jsonl").open("w") as raw:
        for repetition in range(options.repetitions):
            for budget in options.budgets:
                server_cpus, client_cpus = policy[budget]
                for sessions in run.CLIENTS:
                    turn = (repetition + run.CLIENTS.index(sessions)) % len(ARMS)
                    for arm in ARMS[turn:] + ARMS[:turn]:
                        name = f"{budget}-{sessions}-{repetition}-{arm}"
                        try:
                            phases = native(arm, sessions, server_cpus, client_cpus, binaries, options.output / name, options)
                        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                            failures.append(f"{name}: {error}")
                            print(failures[-1], flush=True)
                            continue
                        for phase in phases:
                            phase.update(arm=arm, sessions=sessions, budget=budget, repetition=repetition)
                            raw.write(json.dumps(phase) + "\n")
                            load = phase["kind"] + (f" at {phase['offered']}/s" if phase["offered"] else f" with {phase['extra_ns']} ns" if phase["extra_ns"] else "")
                            cells.setdefault((budget, load, sessions, arm), []).append(
                                {**reduce(phase, len(server_cpus), len(client_cpus)), "repetition": repetition})
                    if budget != "split_2_2":
                        continue
                    # The existing Go client in the same place, as the control.
                    for arm in ("fang", "axum") if repetition % 2 == 0 else ("axum", "fang"):
                        name = f"go-{budget}-{sessions}-{repetition}-{arm}"
                        identity = {"Framework": arm, "Budget": budget, "Repetition": repetition, "Sessions": sessions,
                                    "RequestedServerCPUs": server_cpus, "RequestedClientCPUs": client_cpus}
                        row = run.sample(identity, options.output / name, binaries, ticks, backlog)
                        (options.output / name / "sample.json").write_text(json.dumps(row) + "\n")
                        if row["Status"] != "passed":
                            failures.append(f"{name}: {row.get('Error')}")
                            continue
                        for phase in row["Metrics"]["Phases"]:
                            if phase["Name"] in CLOSED and phase["ServerCPUFraction"] is not None:
                                done = phase["Success"]
                                cells.setdefault((budget, "Go client, " + phase["Name"], sessions, arm), []).append({
                                    "repetition": repetition, "rate": phase["RPS"], "p50": phase["P50NS"] / 1e3, "p95": phase["P95NS"] / 1e3, "p99": phase["P99NS"] / 1e3,
                                    "server_cpu": phase["ServerCPUFraction"], "client_cpu": phase["ClientCPUFraction"],
                                    "server_us": phase["ServerCPUSeconds"] * 1e6 / done, "client_us": phase["ClientCPUSeconds"] * 1e6 / done})
    lines = ["# WebSocket client capacity", "", f"{metadata['cpu_model']}, kernel {metadata['kernel']}, commit {metadata['commit']}, "
             f"thread siblings {siblings}. Medians of {options.repetitions} fresh processes.", "",
             "| Budget | Load | Sessions | Server | Samples | " + " | ".join(title for title, _, _ in COLUMNS) + " |",
             "| --- | --- | ---: | --- | ---: |" + " ---: |" * len(COLUMNS)]
    for (budget, load, sessions, arm), rows in sorted(cells.items(), key=lambda cell: (cell[0][0], cell[0][1], cell[0][2], cell[0][3])):
        values = [format(statistics.median(row[key] for row in rows), form) if key in rows[0] else "n/a" for _, key, form in COLUMNS]
        lines.append(f"| {budget} | {load} | {sessions} | {arm} | {len(rows)} | " + " | ".join(values) + " |")
    lines += ["", *(f"Failed: {failure}" for failure in failures)]
    rows = [{"budget": budget, "load": load, "sessions": sessions, "arm": arm, **row}
            for (budget, load, sessions, arm), found in cells.items() for row in found]
    (options.output / "rows.json").write_text(json.dumps({"metadata": metadata, "failures": failures, "rows": rows}) + "\n")
    (options.output / "summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

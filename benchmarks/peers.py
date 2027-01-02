#!/usr/bin/env python3
"""Compare one more HTTP server with Fang, Gin and Axum, next to a second copy of its own executable.

`warmup` shows how many requests a fresh server needs to reach its speed. `run` takes the samples of one runner. `pool` combines runners and applies the limits below. They are fixed here,
before any result of a counted run is known. This comparison is separate from the default matrix.
"""

import argparse
import gzip
import itertools
import json
import math
import os
from pathlib import Path
import platform
import random
import statistics
import subprocess
import sys

# Isolated mode leaves out this directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import apart
import run


PEERS = {"fiber": "Fiber", "kestrel": "Kestrel"}
OTHERS = {"fang": "Fang", "gin": "Gin", "axum": "Axum"}
BACKLOG = 4096
REQUESTS = 65536
CLIENT_REQUESTS = 4096  # The most requests that the load generator accepts for each client, so a long warm-up takes several rounds.
# Every server of a comparison gets the same warm-up. Kestrel compiles its code in steps while it serves: with separate CPUs it reached
# its speed only after about 400,000 keep-alive requests or 200,000 new connections. The other servers start at their speed.
WARMUP_REQUESTS = {"fiber": {"keep-alive": 32768, "new-tcp": 32768}, "kestrel": {"keep-alive": 524288, "new-tcp": 262144}}
CLIENTS = (16, 64, 256)
RATED_CLIENTS = 64
SHARES = (50, 80)  # Percent of the throughput of the slowest server.
CALIBRATIONS = 2
# Placement, payload, connection mode, clients, and the share of the capacity or 0 for a client without pacing.
CLOSED_CELLS = [("shared", workload, mode, clients, 0)
                for workload in run.WORKLOADS for mode in ("keep-alive", "new-tcp") for clients in CLIENTS]
CLOSED_CELLS += [("split", "plaintext", mode, clients, 0) for mode in ("keep-alive", "new-tcp") for clients in CLIENTS]
# Bursts on one fresh server, to see when its speed stops changing.
WARMUP_BURSTS = 32
WARMUP_BURST_REQUESTS = 32768
RATED_CELLS = [("split", "plaintext", "keep-alive", RATED_CLIENTS, share) for share in SHARES]

MIN_RUNNERS = 6
AGREEING_RUNNERS = 0.75


class Limit:
    """What one metric needs before a difference counts, in percent.

    `mean` bounds the change between the two copies over all cells. `half_width` bounds their interval in one cell.
    `floor` is the smallest change between two servers that is reported as a difference.
    """
    def __init__(self, label, mean, half_width, floor):
        self.label, self.mean, self.half_width, self.floor = label, mean, half_width, floor


LIMITS = {
    "requests_per_second": Limit("Req/s", 2, 5, 3),
    "p50_ms": Limit("P50", 3, 10, 5),
    "p95_ms": Limit("P95", 5, 15, 10),
    "p99_ms": Limit("P99", 5, 20, 10),
    "server_cpu_us_per_request": Limit("Server CPU/req", 2, 5, 3),
    "server_peak_rss_mib": Limit("Peak RSS", 3, 10, 5),
}


def arms(peer):
    return (*OTHERS, peer, f"{peer}-copy")


def order(peer, runner, repetition, cell):
    """Shuffle the servers of a cell. The seed makes the order of a run reproducible."""
    shuffled = list(arms(peer))
    random.Random(f"{runner}/{repetition}/{cell}").shuffle(shuffled)
    return shuffled


def options(peer, places, cell, **rest):
    placement, _, mode, clients, share = cell
    total = WARMUP_REQUESTS[peer][mode]
    rounds = math.ceil(total / clients / CLIENT_REQUESTS)
    common = dict(placement=placement, cpus=places[placement], requested_backlog=BACKLOG, warmup_requests=total // rounds,
                  warmup_rounds=rounds,
                  sampling=False, memory_after=True, extended_tail=True, stagger_ms=0, trace=False, cell=list(cell))
    if share:
        return dict(common, variant=f"rate-{share}-{placement}", batch=run.RATE_BATCH, requests=run.RATE_REQUESTS, **rest)
    return dict(common, variant=f"closed-{placement}", requests=REQUESTS, **rest)


def calibrations(peer, runner, places):
    """Find the throughput of every server with the connection reuse of the rated cells, but without a rate."""
    cell = ("split", "plaintext", "keep-alive", RATED_CLIENTS, 0)
    for repetition in range(1, CALIBRATIONS + 1):
        for arm in order(peer, runner, repetition, ("calibration", *cell)):
            yield arm, cell, repetition, dict(options(peer, places, cell), variant="calibration", batch=run.RATE_BATCH,
                                              requests=run.RATE_REQUESTS)


def cases(peer, runner, places, repetitions, capacity):
    for repetition in range(1, repetitions + 1):
        for cell in CLOSED_CELLS + RATED_CELLS:
            rate = dict(offered_share=cell[-1], rate=int(capacity * cell[-1] / 100)) if cell[-1] else {}
            for arm in order(peer, runner, repetition, cell):
                yield arm, cell, repetition, options(peer, places, cell, **rate)


def compact(row, output):
    """Reduce a sample to its values. The time of every request stays in a compressed file."""
    diagnostic = row["diagnostic"]
    result = dict(kind="compared", arm=row["framework"], cell=diagnostic["cell"], repetition=row["repetition"],
                  rate=diagnostic.get("rate"), logs=row["logs"], status=row["status"], reason=row["reason"])
    path = output / row["logs"] / "measurement.json"
    if path.is_file():
        (path.parent / "measurement.json.gz").write_bytes(gzip.compress(path.read_bytes(), mtime=0))
        path.unlink()
    if row["status"] != "passed":
        return result
    # The times of the warm-up requests are large and not a result.
    (path.parent / "warmup.json").unlink(missing_ok=True)
    measurement, memory = row["measurement"], row["memory_after"]
    pss = (memory["smaps_rollup"]["value"] or {}).get("Pss")
    values = dict(run.latency_metrics(row), **{"p99.9_ms": measurement["latency_ms"]["p99.9"]},
                  server_pss_after_mib=None if pss is None else pss / 2**20,
                  server_threads_after=(memory["status"]["value"] or {}).get("Threads"))
    load = measurement.get("load")
    if load:
        values["achieved_ratio"] = load["achieved_ratio"]
        result.update(rate_met=load["rate_met"], client_limits=load["client_limits"])
    return dict(result, values=values, successes=measurement["successes"], connections=measurement["connections"])


def warmup(names, bin_dir, output):
    """Send bursts to one fresh process of each server on its own CPUs, as in the split cells.

    The bursts show how many requests a server needs until neither its speed nor its tail changes any more.
    """
    output.mkdir(parents=True, exist_ok=True)
    cpus = run.placements(sorted(os.sched_getaffinity(0)))["split"]
    lines = ["## Speed of a fresh server", "", f"{RATED_CLIENTS} clients send `/plaintext` in bursts of {WARMUP_BURST_REQUESTS:,} requests. "
             "Server and client have separate CPUs. Each value is req/s / P99 ms / server CPU µs per request."]
    for mode, batch in (("keep-alive", 16), ("new-tcp", 1)):
        columns = [fresh_bursts(name, mode, batch, bin_dir.resolve(), output, cpus) for name in names]
        lines += ["", f"### {mode}", "", "| Requests before | " + " | ".join(names) + " |", "| ---: |" + " ---: |" * len(names)]
        lines += [f"| {burst * WARMUP_BURST_REQUESTS:,} | " + " | ".join(row) + " |" for burst, row in enumerate(zip(*columns))]
    (output / "warmup.md").write_text("\n".join(lines) + "\n")


def fresh_bursts(name, mode, batch, bin_dir, output, cpus):
    logs = output / f"warmup-{mode}-{name}"
    logs.mkdir()
    command, env = run.pinned([executable(bin_dir, name)], dict(os.environ), cpus["server"])
    with (logs / "server.log").open("w") as out:
        server = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=out, env=env)
    try:
        port = run.await_port(server, logs / "server.log")
        rows = []
        for burst in range(WARMUP_BURSTS):
            before = run.cpu_ticks(server.pid)
            found, _ = run.request_phase(bin_dir / "client", port, "plaintext", RATED_CLIENTS, WARMUP_BURST_REQUESTS // RATED_CLIENTS,
                                         batch, logs, f"burst-{burst}", dict(os.environ), cpus=cpus["client"])
            (logs / f"burst-{burst}.json").unlink()
            if found["status"] != "passed":
                raise RuntimeError(f"{name}: burst {burst} failed")
            used = 1e6 * (run.cpu_ticks(server.pid) - before) / os.sysconf("SC_CLK_TCK") / WARMUP_BURST_REQUESTS
            rows.append(f"{found['requests_per_second']:,.0f} / {found['latency_ms']['p99']:.2f} / {used:.1f}")
        server.stdin.close()
        if server.wait(timeout=run.SERVER_TIMEOUT):
            raise RuntimeError(f"{name} did not stop cleanly")
        return rows
    finally:
        if server.poll() is None:
            server.kill()
            server.wait()


def executable(bin_dir, name):
    """A server is one file, or a directory with its executable and the files that this needs."""
    path = bin_dir / name
    return path / name.removesuffix("-copy") if path.is_dir() else path


def host(cpus, client):
    """Describe this runner. The build job records the toolchains."""
    lines = Path("/proc/cpuinfo").read_text().splitlines()
    return dict(
        cpu_model=next((line.split(":", 1)[1].strip() for line in lines if line.startswith("model name")), None),
        cpu_affinity=cpus, uname=platform.uname()._asdict(), runner_image=os.getenv("ImageVersion"),
        run_id=os.getenv("GITHUB_RUN_ID"), run_attempt=os.getenv("GITHUB_RUN_ATTEMPT"),
        open_file_limit=run.resource.getrlimit(run.resource.RLIMIT_NOFILE)[0],
        client_version=subprocess.check_output([client, "--version"], text=True).strip())


def measure(peer, runner, repetitions, bin_dir, output):
    output.mkdir(parents=True, exist_ok=True)
    binaries = {name: executable(bin_dir.resolve(), name) for name in (*arms(peer), "client")}
    identity = run.binary_identity(binaries)
    if identity[peer] != identity[f"{peer}-copy"]:
        raise ValueError(f"the copy of the {peer} executable differs")
    cpus = sorted(os.sched_getaffinity(0))
    places = run.placements(cpus)
    # The harness gives a Go server the number of CPUs that its placement has.
    env = dict(os.environ)
    calibration = run.calibrate_send_q()
    report = dict(schema_version=1, matrix="peers", peer=peer, runner=runner, repetitions=repetitions, status="incomplete",
                  warmup_requests=WARMUP_REQUESTS[peer],
                  commit=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
                  metadata=host(cpus, binaries["client"]), binaries=identity, placements=places,
                  send_q_calibration=calibration, calibration=[], samples=[])

    def save():
        (output / "peers-results.json").write_text(json.dumps(report, indent=1) + "\n")

    def publish():
        save()
        (output / "summary.md").write_text(summary([report]))

    def take(arm, cell, repetition, diagnostic):
        _, workload, mode, clients, _ = cell
        row = run.sample(arm, workload, clients, mode, repetition, binaries, output, env, diagnostic, calibration)
        if row["status"] != "passed":
            print(f"{row['logs']}: {row['reason']}", file=sys.stderr)
        return compact(row, output)

    speeds = {}
    for case in calibrations(peer, runner, places):
        row = take(*case)
        report["calibration"].append(row)
        if row["status"] != "passed":
            report["status"] = "failed"
            publish()
            return 1
        speeds.setdefault(row["arm"], []).append(row["values"]["requests_per_second"])
    report["capacity"] = min(statistics.median(values) for values in speeds.values())
    for case in cases(peer, runner, places, repetitions, report["capacity"]):
        report["samples"].append(take(*case))
        save()
    report["status"] = "passed" if all(row["status"] == "passed" for row in report["samples"]) else "failed"
    publish()
    return 0 if report["status"] == "passed" else 1


def cells(reports):
    found = {tuple(row["cell"]) for report in reports for row in report["samples"]}
    return [cell for cell in CLOSED_CELLS + RATED_CELLS if cell in found]


def change(reports, cell, first, second, metric):
    return apart.change(reports, cell, ("compared", first), ("compared", second), metric)


def metrics_of(cell):
    """At a fixed rate the throughput is given, so it is not a result."""
    return [metric for metric in LIMITS if not (cell[-1] and metric == "requests_per_second")]


def copies(reports, peer):
    """Judge every metric by the two copies of one executable."""
    result = {}
    for metric, limit in LIMITS.items():
        found = {cell: change(reports, cell, f"{peer}-copy", peer, metric) for cell in cells(reports) if metric in metrics_of(cell)}
        known = [interval["percent"] for interval in found.values() if interval]
        mean = 100 * math.expm1(statistics.mean(math.log1p(value / 100) for value in known)) if known else None
        result[metric] = dict(mean=mean, usable=mean is not None and abs(mean) <= limit.mean, cells=found)
    return result


def verdict(found, same, limit):
    """Name the direction of a difference, or say why there is none."""
    if found is None or same is None or "low" not in found or "low" not in same:
        return "one runner"
    if (same["high"] - same["low"]) / 2 > limit.half_width:
        return "too noisy"
    noise = max(abs(same["low"]), abs(same["high"]), limit.floor)
    agreeing = max(found["higher"], found["runners"] - found["higher"])
    if (not apart.excludes_zero(found) or abs(found["percent"]) <= noise
            or agreeing < AGREEING_RUNNERS * found["runners"]):
        return "not shown"
    return "higher" if found["percent"] > 0 else "lower"


def cell_name(cell):
    placement, workload, mode, clients, share = cell
    return " | ".join((placement, workload, mode, str(clients), f"{share}%" if share else "unpaced"))


def summary(reports):
    first = reports[0]
    peer = first["peer"]
    labels = {**OTHERS, peer: PEERS[peer], f"{peer}-copy": f"{PEERS[peer]}, second copy"}
    rows = [row for report in reports for row in report["samples"]]
    failed = [row for row in rows if row["status"] != "passed"]
    lines = [
        f"## {PEERS[peer]} next to Fang, Gin and Axum: {len(reports)} runner(s)", "",
        f"Commit `{first['commit']}` · {first['metadata']['client_version']} · {len(rows)} samples, {len(failed)} failed · "
        f"{sum(row.get('successes', 0) for row in rows):,} measured requests", "",
        "Warm-up of every server: " + ", ".join(f"{count:,} {mode} requests" for mode, count in WARMUP_REQUESTS[peer].items()), "",
        "CPU models: " + ", ".join(sorted(str(report["metadata"]["cpu_model"]) for report in reports)), "",
        "`shared`: server and client use the same CPUs. `split`: each has its own half. Values are medians over the runners "
        "of the median of their repetitions.", "",
        "| CPUs | Payload | Mode | Clients | Load | Server | Req/s | P50 ms | P95 ms | P99 ms | Server CPU µs/req | Client CPU µs/req "
        "| Peak RSS MiB | PSS after MiB | Threads |",
        "| --- | --- | --- | ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    shown = (("requests_per_second", 0), ("p50_ms", 3), ("p95_ms", 3), ("p99_ms", 3), ("server_cpu_us_per_request", 1),
             ("client_cpu_us_per_request", 1), ("server_peak_rss_mib", 1), ("server_pss_after_mib", 1), ("server_threads_after", 0))
    for cell, arm in itertools.product(cells(reports), arms(peer)):
        medians = [(apart.median_value(reports, "compared", cell, arm, metric), digits) for metric, digits in shown]
        lines.append(f"| {cell_name(cell)} | {labels[arm]} | " + " | ".join(
            "n/a" if value is None else f"{value:,.{digits}f}" for value, digits in medians) + " |")

    control = copies(reports, peer)
    lines += ["", "### Two copies of the same executable", "",
              "| Metric | Mean change over all cells | Limit | Use this metric | Widest interval in a cell |", "| --- | ---: | ---: | --- | ---: |"]
    for metric, found in control.items():
        limit = LIMITS[metric]
        halves = [(interval["high"] - interval["low"]) / 2 for interval in found["cells"].values() if interval and "low" in interval]
        lines.append(f"| {limit.label} | {apart.show(found['mean'])}% | ±{limit.mean}% | {'yes' if found['usable'] else '**no**'} | "
                     f"{'±' + apart.show(max(halves)) + ' points' if halves else 'n/a'} |")

    lines += ["", f"### {PEERS[peer]} against each server", "",
              "Mean over the runners of the median paired change, with its 95% interval. A difference counts only if the interval excludes "
              "zero, the change exceeds both the floor of the metric and the interval of the two copies in that cell, and "
              f"{AGREEING_RUNNERS:.0%} of the runners agree.", "",
              "| CPUs | Payload | Mode | Clients | Load | Against | Metric | Change | Result |",
              "| --- | --- | --- | ---: | --- | --- | --- | --- | --- |"]
    for cell, other in itertools.product(cells(reports), OTHERS):
        for metric in metrics_of(cell):
            found = change(reports, cell, peer, other, metric)
            result = verdict(found, control[metric]["cells"][cell], LIMITS[metric]) if control[metric]["usable"] else "metric not usable"
            lines.append(f"| {cell_name(cell)} | {OTHERS[other]} | {LIMITS[metric].label} | {apart.show_change(found)} | {result} |")

    rated = [row for row in rows if row["cell"][-1] and row["status"] == "passed"]
    if rated:
        lines += ["", "### Fixed rates", "", "| Load | Server | Samples | Lowest achieved share | Missed rate | Client was the limit |",
                  "| --- | --- | ---: | ---: | ---: | ---: |"]
        for share, arm in itertools.product(SHARES, arms(peer)):
            found = [row for row in rated if row["cell"][-1] == share and row["arm"] == arm]
            if found:
                lines.append(f"| {share}% | {labels[arm]} | {len(found)} | {min(row['values']['achieved_ratio'] for row in found):.1%} | "
                             f"{sum(not row['rate_met'] for row in found)} | {sum(bool(row['client_limits']) for row in found)} |")
    if failed:
        lines += ["", "### Failed samples", "", *(f"- `{row['logs']}`: {row['reason']}" for row in failed)]
    if len(reports) < MIN_RUNNERS:
        lines += ["", f"This is not a result. Pool at least {MIN_RUNNERS} runners before you use a number from these tables."]
    return "\n".join(lines) + "\n"


def pool(output, paths):
    reports = [json.loads(path.read_text()) for path in paths]
    if len({json.dumps([report["schema_version"], report["matrix"], report["peer"], report["commit"], report["binaries"]], sort_keys=True)
            for report in reports}) != 1:
        raise ValueError("the results are not from the same servers, client and version of this comparison")
    if len({report["runner"] for report in reports}) != len(reports):
        raise ValueError("a runner is listed twice")
    output.write_text(summary(reports))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("run")
    one.add_argument("--peer", choices=tuple(PEERS), required=True)
    one.add_argument("--runner", type=int, required=True, help="number of this runner, which also sets the order of the servers")
    one.add_argument("--repetitions", type=int, required=True)
    one.add_argument("--bin-dir", type=Path, required=True)
    one.add_argument("--output", type=Path, required=True)
    fresh = commands.add_parser("warmup")
    fresh.add_argument("--bin-dir", type=Path, required=True)
    fresh.add_argument("--output", type=Path, required=True)
    fresh.add_argument("servers", nargs="+")
    several = commands.add_parser("pool")
    several.add_argument("--output", type=Path, required=True)
    several.add_argument("results", type=Path, nargs="+", help="peers-results.json of each runner")
    args = parser.parse_args()
    if args.command == "run":
        return measure(args.peer, args.runner, args.repetitions, args.bin_dir, args.output)
    if args.command == "warmup":
        return warmup(args.servers, args.bin_dir, args.output)
    return pool(args.output, args.results)


if __name__ == "__main__":
    sys.exit(main())

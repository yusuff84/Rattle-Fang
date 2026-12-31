"""Compare several Fang servers and Axum at equal rates of new connections, with one request each and the common client of master.

The placements, loads and checks are those of the fixed-rate matrix in benchmarks/run.py. Here each request asks the server to close its
connection, only Fang and Axum set the rate, Fang has a second copy, and 16 clients and a load of 25% are added. Every server also runs
without a rate. Arguments: directory with the binaries, output directory, placement, repetitions, number of this runner, and `spin` if
the client must not sleep, as in benchmarks/apart.py."""
import json, os, shutil, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "benchmarks"))
import apart
import run

ARMS = ("fixed", "same", "first", "both", "whole", "axum")  # `same` is a copy of `fixed`.
SHARES = (25, *run.RATE_SHARES)
SPIN = "spin" in sys.argv[6:]
CALIBRATED = ("fixed", "axum")  # The slower of the two sets the rate of a cell.
CLIENTS = (16, *run.RATE_CLIENTS)
snapshots = []
plain_snapshot = run.cpu_snapshot


def cpu_times():
    """Busy, stolen and all ticks of each CPU."""
    result = {}
    with open("/proc/stat") as stat:
        for line in stat:
            name, *fields = line.split()
            if name.startswith("cpu") and name != "cpu":
                user, nice, system, idle, waiting, irq, softirq, steal = map(int, fields[:8])
                busy = user + nice + system + irq + softirq
                result[int(name[3:])] = (busy, steal, busy + idle + waiting + steal)
    return result


def cpu_snapshot(pid):
    """The harness calls this right before and right after the client of a measurement."""
    snapshots.append(cpu_times())
    return plain_snapshot(pid)


def balanced(names, row):
    """A Williams design for an even number of names: over len(names) rows each name has every position once and directly
    follows every other name once."""
    n = len(names)
    first, low, high = [0], 1, n - 1
    while len(first) < n:
        first.append(low if len(first) % 2 else high)
        low, high = (low + 1, high) if len(first) % 2 == 0 else (low, high - 1)
    return [names[(x + row) % n] for x in first]


def options(places, placement, variant, clients, **rest):
    # The client accepts at most 4,096 requests for each of its connections in flight.
    # At the lowest load a full sample would take twice as long.
    requests = run.RATE_REQUESTS // (2 if rest.get("offered_share") == SHARES[0] else 1)
    return dict(run.rate_options(places, placement, variant, **rest), batch=1, spin=SPIN, requests=min(requests, clients * apart.MAX_REQUESTS_PER_CLIENT))


def take(arm, clients, repetition, diagnostic, binaries, output, env):
    # A file that stays keeps the same memory pages for the whole job, and so gives one server the same small advantage in every round.
    fresh = output / "server"
    shutil.copyfile(binaries[arm], fresh)
    fresh.chmod(0o755)
    snapshots.clear()
    row = run.sample(arm, "plaintext", clients, "new-tcp", repetition, {**binaries, arm: fresh}, output, env, diagnostic)
    fresh.unlink()
    result = dict(server=arm, clients=clients, repetition=repetition, share=diagnostic.get("offered_share"), rate=diagnostic.get("rate"),
                  status=row["status"], reason=row["reason"])
    if row["status"] == "passed":
        measurement, resources = row["measurement"], run.latency_metrics(row)
        result.update(rps=round(measurement["requests_per_second"]), connections=measurement["connections"], **{
            name: round(resources[name], 4) for name in ("server_cpu_us_per_request", "client_cpu_us_per_request", "server_switches_per_request",
                                                         "server_peak_rss_mib") if resources[name] is not None})
        if len(snapshots) == 2:
            before, after = snapshots
            shares = {cpu: [round((after[cpu][k] - before[cpu][k]) / max(after[cpu][2] - before[cpu][2], 1), 4) for k in (0, 1)] for cpu in after}
            result.update(busy={side: [shares[cpu][0] for cpu in diagnostic["cpus"][side]] for side in ("server", "client")},
                          stolen=max(value[1] for value in shares.values()))
        result["loop_us"] = {name: round(1000 * value, 3) for name, value in measurement["latency_ms"].items()}
        if "rate" in diagnostic:
            raw = json.loads((output / row["logs"] / "measurement.json").read_bytes())
            times = apart.request_times(raw, clients, diagnostic["rate"])
            for name, is_first in (("first", True), ("kept", False)):
                part = sorted(time for time, dial in zip(raw["wire_ns"], raw["dial_ns"]) if bool(dial) == is_first)
                times.update({f"server_{name}_p50_us": apart.quantile(part, 500), f"server_{name}_p99_us": apart.quantile(part, 990)} if part else {})
            load = measurement["load"]
            result.update({name: round(value, 3) for name, value in times.items()}, drift_ns=load["clock_drift_ns"],
                          late_p50_us=round(1000 * load["late_p50_ms"], 3), late_p99_us=round(1000 * load["late_p99_ms"], 3),
                          exchange_p99_us=round(1000 * load["exchange_p99_ms"], 3), client_cpu_share=round(load["client_cpu_share"], 4),
                          rate_met=load["rate_met"], client_limits=load["client_limits"])
    shutil.rmtree(output / row["logs"])
    return result


def main():
    bin_dir, output, placement, repetitions, runner = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
    output.mkdir(parents=True, exist_ok=True)
    run.cpu_snapshot = cpu_snapshot
    binaries = {name: bin_dir / name for name in (*ARMS, "client")}
    places = run.placements(sorted(os.sched_getaffinity(0)))
    env = dict(os.environ)
    print(json.dumps(dict(kind="places", placement=placement, spin=SPIN, places=places[placement],
                          binaries={name: value["sha256"] for name, value in run.binary_identity(binaries).items()})), flush=True)
    found = {}
    for repetition in range(1, repetitions + 1):
        for number, clients in enumerate(CLIENTS):
            for arm in balanced(ARMS, runner * repetitions + repetition + number):
                row = take(arm, clients, repetition, options(places, placement, "calibration", clients), binaries, output, env)
                print(json.dumps(dict(kind="calibration", **row)), flush=True)
                if row["status"] != "passed":
                    return 1
                if arm in CALIBRATED:
                    found.setdefault(clients, {}).setdefault(arm, []).append(row["rps"])
    capacities = {clients: min(statistics.median(values) for values in by_arm.values()) for clients, by_arm in found.items()}
    cells, failed = [(clients, share) for clients in CLIENTS for share in SHARES], 0
    for repetition in range(repetitions):
        for number, (clients, share) in enumerate(cells):
            for arm in balanced(ARMS, runner * repetitions + repetition + number):
                row = take(arm, clients, repetition + 1, options(places, placement, f"rate-{share}", clients, offered_share=share,
                                                                 rate=int(capacities[clients] * share / 100)), binaries, output, env)
                failed += row["status"] != "passed"
                print(json.dumps(dict(kind="rated", **row)), flush=True)
    print(json.dumps(dict(kind="end", failed=failed)), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

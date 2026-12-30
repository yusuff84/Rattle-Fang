"""Compare several Fang servers and Axum at equal rates, with the receive times of benchmarks/apart.py.

`apart` gives the server one thread of a core and leaves the other one idle. `split` gives server and client a core each.
In both, the client has a whole core of its own. Arguments: directory with the binaries, output directory, placement,
repetitions, number of this runner."""
import json, os, shutil, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "benchmarks"))
import apart
import run

ARMS = {"apart": ("base", "same", "due", "single", "both", "axum"), "split": ("base", "same", "due", "copy", "both", "axum")}
CALIBRATED = ("base", "axum")  # As in apart.py, the slower of the two sets the rate of a cell.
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


def options(placement, places, variant, clients, **rest):
    return dict(variant=variant, placement=placement, cpus=places, batch=run.RATE_BATCH, stagger_ms=0, trace=False, extended_tail=True,
                requests=min(apart.REQUESTS, clients * apart.MAX_REQUESTS_PER_CLIENT), **rest)


def take(arm, clients, repetition, diagnostic, binaries, output, env):
    # A file that stays keeps the same memory pages for the whole job, and so gives one server the same small advantage in every round.
    fresh = output / "server"
    shutil.copyfile(binaries[arm], fresh)
    fresh.chmod(0o755)
    snapshots.clear()
    row = run.sample(arm, "plaintext", clients, "keep-alive", repetition, {**binaries, arm: fresh}, output, env, diagnostic)
    fresh.unlink()
    result = dict(server=arm, clients=clients, repetition=repetition, share=diagnostic.get("offered_share"), rate=diagnostic.get("rate"),
                  status=row["status"], reason=row["reason"])
    if row["status"] == "passed":
        measurement, resources = row["measurement"], run.latency_metrics(row)
        result.update(rps=round(measurement["requests_per_second"]), **{name: round(resources[name], 4) for name in (
            "server_cpu_us_per_request", "client_cpu_us_per_request", "server_switches_per_request", "server_peak_rss_mib") if resources[name] is not None})
        if len(snapshots) == 2:
            before, after = snapshots
            shares = {cpu: [round((after[cpu][k] - before[cpu][k]) / max(after[cpu][2] - before[cpu][2], 1), 4) for k in (0, 1)] for cpu in after}
            result.update(busy={side: [shares[cpu][0] for cpu in cpus] for side, cpus in diagnostic["cpus"].items()},
                          stolen=max(value[1] for value in shares.values()))
        if "rate" in diagnostic:
            raw = json.loads((output / row["logs"] / "measurement.json").read_bytes())
            try:
                times = apart.request_times(raw, clients, diagnostic["rate"], True)
            except ValueError as error:
                return dict(result, status="failed", reason=str(error))
            for name, is_first in (("first", True), ("kept", False)):
                part = sorted(time for time, dial in zip(raw["arrival_ns"], raw["dial_ns"]) if bool(dial) == is_first)
                times.update({f"server_{name}_p50_us": apart.quantile(part, 500), f"server_{name}_p99_us": apart.quantile(part, 990)} if part else {})
            load = measurement["load"]
            result.update({name: round(value, 3) for name, value in times.items()}, drift_ns=raw.get("clock_drift_ns"),
                          late_p50_us=round(1000 * load["late_p50_ms"], 3), late_p99_us=round(1000 * load["late_p99_ms"], 3),
                          exchange_p99_us=round(1000 * load["exchange_p99_ms"], 3), client_cpu_share=round(load["client_cpu_share"], 4),
                          rate_met=load["rate_met"], client_limits=load["client_limits"])
    shutil.rmtree(output / row["logs"])
    return result


def main():
    bin_dir, output, placement, repetitions, runner = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
    output.mkdir(parents=True, exist_ok=True)
    run.cpu_snapshot = cpu_snapshot
    arms = ARMS[placement]
    binaries = {name: bin_dir / name for name in (*arms, "client")}
    cpus = sorted(os.sched_getaffinity(0))
    split = run.placements(cpus)["split"]
    places = {"apart": apart.placement(cpus), "split": {"server": split["server"], "idle": [], "client": split["client"]}}[placement]
    env = dict(os.environ, GOMAXPROCS=str(len(cpus)))
    print(json.dumps(dict(kind="places", placement=placement, places=places,
                          binaries={name: value["sha256"] for name, value in run.binary_identity(binaries).items()})), flush=True)
    found = {}
    for repetition in range(1, apart.CALIBRATIONS + 1):
        for clients in apart.CLIENTS:
            for arm in CALIBRATED if repetition % 2 else CALIBRATED[::-1]:
                row = take(arm, clients, repetition, options(placement, places, "calibration", clients), binaries, output, env)
                print(json.dumps(dict(kind="calibration", **row)), flush=True)
                if row["status"] != "passed":
                    return 1
                found.setdefault(clients, {}).setdefault(arm, []).append(row["rps"])
    capacities = {clients: min(statistics.median(values) for values in by_arm.values()) for clients, by_arm in found.items()}
    cells = [(clients, share) for clients in apart.CLIENTS for share in apart.SHARES]
    failed = 0
    for repetition in range(repetitions):
        for number, (clients, share) in enumerate(cells):
            for arm in balanced(arms, runner * repetitions + repetition + number):
                row = take(arm, clients, repetition + 1, options(placement, places, f"compared-{share}", clients, offered_share=share,
                                                                 rate=int(capacities[clients] * share / 100), arrivals=True), binaries, output, env)
                failed += row["status"] != "passed"
                print(json.dumps(dict(kind="rated", **row)), flush=True)
    print(json.dumps(dict(kind="end", failed=failed)), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

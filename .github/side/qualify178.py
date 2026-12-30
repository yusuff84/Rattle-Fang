"""Compare two revisions of the shared load generator in every cell of `matrix=rate`, with an A/A pair of servers in each cell.

Each sample is one of `benchmarks/run.py`: a fresh server, warm-up, 131,072 requests at a fixed rate. The slower of Fang and Axum,
measured without a rate by the old client, sets the rate of a cell. Arguments: directory with the binaries, output directory,
placement, repetitions, number of this runner."""
import json, math, os, shutil, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "benchmarks"))
import run

SERVERS, CLIENTS = ("base", "same", "axum"), ("old", "new")  # `same` is a copy of `base`.
LABELS = (("p50", 50), ("p95", 95), ("p99", 99), ("p99.9", 99.9))


def balanced(names, row):
    """A Williams design for an even number of names: over len(names) rows each name has every position once and directly
    follows every other name once."""
    n, first, low, high = len(names), [0], 1, len(names) - 1
    while len(first) < n:
        first.append(low if len(first) % 2 else high)
        low, high = (low + 1, high) if len(first) % 2 == 0 else (low, high - 1)
    return [names[(x + row) % n] for x in first]


def quantiles(name, values):
    ordered = sorted(values)
    return {f"{name}_{label}_us": round(ordered[math.ceil(len(ordered) * percent / 100) - 1] / 1000, 3) for label, percent in LABELS} if ordered else {}


def take(server, client, concurrency, repetition, options, binaries, output, env):
    # A file that stays keeps the same memory pages for the whole job, and so gives one server the same small advantage in every round.
    fresh = output / "server"
    shutil.copyfile(binaries[server], fresh)
    fresh.chmod(0o755)
    row = run.sample(server, "plaintext", concurrency, "keep-alive", repetition, {**binaries, server: fresh, "client": binaries[client]}, output, env, options)
    fresh.unlink()
    result = dict(server=server, client=client, clients=concurrency, repetition=repetition, share=options.get("offered_share"), rate=options.get("rate"),
                  status=row["status"], reason=row["reason"])
    if row["status"] == "passed":
        measurement, resources = row["measurement"], run.latency_metrics(row)
        result.update(rps=round(measurement["requests_per_second"]), connections=measurement["connections"],
                      **{name: round(resources[name], 4) for name in ("server_cpu_us_per_request", "client_cpu_us_per_request", "server_switches_per_request")
                         if resources[name] is not None})
        if "rate" in options:
            raw, load = json.loads((output / row["logs"] / "measurement.json").read_bytes()), measurement["load"]
            parts = raw["latency_ns"], raw["blocked_ns"], raw["late_ns"], raw["dial_ns"]
            exchange = [total - blocked - late - dial for total, blocked, late, dial in zip(*parts)]
            result.update(**quantiles("latency", raw["latency_ns"]), **quantiles("late", raw["late_ns"]), **quantiles("exchange", exchange),
                          **quantiles("dial", [dial for dial in raw["dial_ns"] if dial]),
                          **quantiles("first", [time for time, dial in zip(exchange, raw["dial_ns"]) if dial]),
                          **quantiles("kept", [time for time, dial in zip(exchange, raw["dial_ns"]) if not dial]),
                          late_share=round(load["slowest_percent_share"]["late"], 4), client_cpu_share=round(load["client_cpu_share"], 4),
                          rate_met=load["rate_met"], client_limits=load["client_limits"])
    shutil.rmtree(output / row["logs"])
    return result


def main():
    bin_dir, output, placement, repetitions, runner = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
    output.mkdir(parents=True, exist_ok=True)
    binaries = {name: bin_dir / name for name in SERVERS} | {name: bin_dir / f"client-{name}" for name in CLIENTS} | {"client": bin_dir / "client-old"}
    cpus = sorted(os.sched_getaffinity(0))
    places, env = run.placements(cpus), dict(os.environ, GOMAXPROCS=str(len(cpus)))
    print(json.dumps(dict(kind="places", placement=placement, places=places[placement],
                          binaries={name: value["sha256"] for name, value in run.binary_identity(binaries).items()})), flush=True)
    found = {}
    for repetition in range(1, run.RATE_CALIBRATIONS + 1):
        for concurrency in run.RATE_CLIENTS:
            for server in ("base", "axum") if repetition % 2 else ("axum", "base"):
                row = take(server, "old", concurrency, repetition, run.rate_options(places, placement, "calibration"), binaries, output, env)
                print(json.dumps(dict(kind="calibration", **row)), flush=True)
                if row["status"] != "passed":
                    return 1
                found.setdefault(concurrency, {}).setdefault(server, []).append(row["rps"])
    capacities = {concurrency: min(statistics.median(values) for values in servers.values()) for concurrency, servers in found.items()}
    names, failed = [(server, client) for server in SERVERS for client in CLIENTS], 0
    for repetition in range(repetitions):
        for number, (concurrency, share) in enumerate((concurrency, share) for concurrency in run.RATE_CLIENTS for share in run.RATE_SHARES):
            options = run.rate_options(places, placement, f"rate-{share}", offered_share=share, rate=int(capacities[concurrency] * share / 100))
            for server, client in balanced(names, runner * repetitions + repetition + number):
                row = take(server, client, concurrency, repetition + 1, options, binaries, output, env)
                failed += row["status"] != "passed"
                print(json.dumps(dict(kind="qualified", **row)), flush=True)
    print(json.dumps(dict(kind="end", failed=failed)), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

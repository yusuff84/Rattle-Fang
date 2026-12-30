"""Compare the servers with two schedules: the official one, in which neighbors reconnect one after another, and an even one.

`apart` and `split` use the client that never sleeps. `single` is the layout 1 + 3 of `matrix=rate` with the official client.
Arguments: directory with the binaries, output directory, placement, repetitions, number of this runner."""
import json, os, shutil, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "benchmarks"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import apart
import apart175 as shared
import exact176
import run

ARMS, RULES = ("base", "due", "both", "axum"), ("groups", "even")
CLIENTS, SHARES = (256, 1024), (50, 65, 80)  # Up to 64 clients the two schedules are the same.


def groups(clients, per_client, rule):
    """The numbers of new connections that follow each other in the schedule."""
    batch, found, length = run.RATE_BATCH, set(), 0
    first = [batch - place * batch // clients if rule == "groups" else batch - place * batch // min(clients, batch) % batch for place in range(clients)]
    for request in range(per_client):
        for place in range(clients):
            if request >= first[place] and (request - first[place]) % batch == 0:
                length += 1
            elif length:
                found.add(length)
                length = 0
    return sorted(found | ({length} if length else set())), sum(first)


def official(rule, arm, clients, share, rate, repetition, places, binaries, output, env):
    """One sample with the official client: the latency since the due time and its parts."""
    fresh = output / "server"
    shutil.copyfile(binaries[arm], fresh)
    fresh.chmod(0o755)
    row = run.sample(arm, "plaintext", clients, "keep-alive", repetition, {**binaries, arm: fresh, "client": binaries["client" if rule == "groups" else "client-even"]},
                     output, env, shared.options("single", places, f"{rule}-{share}", clients, offered_share=share, rate=rate, arrivals=False))
    fresh.unlink()
    if row["status"] != "passed":
        raise RuntimeError(f"{rule}: {row['reason']}")
    raw, load, resources = json.loads((output / row["logs"] / "measurement.json").read_bytes()), row["measurement"]["load"], run.latency_metrics(row)
    rest = [total - blocked - late - dial for total, blocked, late, dial in zip(raw["latency_ns"], raw["blocked_ns"], raw["late_ns"], raw["dial_ns"])]
    result = dict(server=arm, clients=clients, rate=rate, rps=round(row["measurement"]["requests_per_second"]), connections=raw["connections"], client_limits=load["client_limits"], rate_met=load["rate_met"],
                  **{name: round(resources[name], 4) for name in ("server_cpu_us_per_request", "client_cpu_us_per_request", "server_switches_per_request") if resources[name] is not None})
    for name, values in (("latency", raw["latency_ns"]), ("late", raw["late_ns"]), ("exchange", rest), ("dial", [dial for dial in raw["dial_ns"] if dial]),
                         ("first", [value for value, dial in zip(rest, raw["dial_ns"]) if dial]), ("kept", [value for value, dial in zip(rest, raw["dial_ns"]) if not dial])):
        ordered = sorted(values)
        result.update({f"{name}_{label}_us": apart.quantile(ordered, permille) for label, permille in (("p50", 500), ("p90", 900), ("p99", 990), ("p99.9", 999))})
    shutil.rmtree(output / row["logs"])
    return result


def main():
    bin_dir, output, placement, repetitions, runner = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
    output.mkdir(parents=True, exist_ok=True)
    binaries = {name: bin_dir / name for name in (*ARMS, "client", "client-even", "exact")}
    cpus = sorted(os.sched_getaffinity(0))
    known = run.placements(cpus)
    places = {"apart": apart.placement(cpus), **{name: {"server": known[name]["server"], "idle": [], "client": known[name]["client"]} for name in ("split", "single")}}[placement]
    env = dict(os.environ, GOMAXPROCS=str(len(cpus)))
    per_client = {clients: min(apart.REQUESTS, clients * apart.MAX_REQUESTS_PER_CLIENT) // clients for clients in CLIENTS}
    print(json.dumps(dict(kind="places", placement=placement, places=places, groups={rule: {clients: groups(clients, per_client[clients], rule) for clients in CLIENTS} for rule in RULES},
                          binaries={name: value["sha256"] for name, value in run.binary_identity(binaries).items()})), flush=True)
    found = {}
    for repetition in range(1, apart.CALIBRATIONS + 1):
        for clients in CLIENTS:
            for arm in shared.CALIBRATED if repetition % 2 else shared.CALIBRATED[::-1]:
                row = shared.take(arm, clients, repetition, shared.options(placement, places, "calibration", clients), binaries, output, env)
                print(json.dumps(dict(kind="calibration", **row)), flush=True)
                if row["status"] != "passed":
                    return 1
                found.setdefault(clients, {}).setdefault(arm, []).append(row["rps"])
    capacities = {clients: min(statistics.median(values) for values in by_arm.values()) for clients, by_arm in found.items()}
    names, failed = [(arm, rule) for arm in ARMS for rule in RULES], 0
    for repetition in range(repetitions):
        for number, (clients, share) in enumerate((clients, share) for clients in CLIENTS for share in SHARES):
            rate = int(capacities[clients] * share / 100)
            for arm, rule in shared.balanced(names, runner * repetitions + repetition + number):
                try:
                    if placement == "single":
                        row = official(rule, arm, clients, share, rate, repetition + 1, places, binaries, output, env)
                    else:
                        row = exact176.exact(arm, clients, rate, True, places, binaries, output, is_even=rule == "even")
                    row = dict(status="passed", **row)
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                    failed, row = failed + 1, dict(status="failed", reason=str(error)[:300], server=arm, clients=clients)
                print(json.dumps(dict(kind="even", rule=rule, repetition=repetition + 1, share=share, **row)), flush=True)
    print(json.dumps(dict(kind="end", failed=failed)), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

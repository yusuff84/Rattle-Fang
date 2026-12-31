"""Does it help if a worker calls one that rests on another CPU? Server and client on different cores, two CPUs each.
Arguments: directory with the binaries, output directory, repetitions, number of this runner, servers, servers that also run with the tracer."""
import json, os, shutil, statistics, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wake218 as wake
import apart, run

CELLS = [(clients, share, polls) for polls in (False, True) for clients in (16, 64, 256, 1024) for share in (50, 65, 80)]
TRACED = ("65e", "80e", "65s", "80s")
plain_phase = wake.plain_phase


def take(arm, clients, repetition, diagnostic, binaries, output, env):
    fresh = output / "server"
    shutil.copyfile(binaries[arm], fresh)
    fresh.chmod(0o755)
    started = time.monotonic()
    row = run.sample(arm, "plaintext", clients, "keep-alive", repetition, {**binaries, arm: fresh}, output, env, diagnostic)
    fresh.unlink()
    logs = output / row["logs"]
    result = dict(server=arm, clients=clients, repetition=repetition, rate=diagnostic.get("rate"), status=row["status"], reason=row["reason"])
    if row["status"] == "passed":
        measurement, resources = row["measurement"], run.latency_metrics(row)
        result.update(rps=round(measurement["requests_per_second"]), **{name: round(resources[name], 4) for name in (
            "server_cpu_us_per_request", "client_cpu_us_per_request", "server_switches_per_request", "server_peak_rss_mib") if resources[name] is not None})
        if "rate" in diagnostic:
            raw, load = json.loads((logs / "measurement.json").read_bytes()), measurement["load"]
            result.update({name: round(value, 3) for name, value in apart.request_times(raw, clients, diagnostic["rate"]).items()})
            kept = sorted(value for value, dial in zip(raw["wire_ns"], raw["dial_ns"]) if not dial)
            result.update(kept_p50_us=wake.at(kept, 500), kept_p99_us=wake.at(kept, 990), kept_p999_us=wake.at(kept, 999), late_p99_us=round(1000 * load["late_p99_ms"], 3),
                          rate_met=load["rate_met"], client_limits=load["client_limits"])
    shutil.rmtree(logs, ignore_errors=True)
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


def main():
    bin_dir, output, repetitions, runner = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), int(sys.argv[3]), int(sys.argv[4])
    arms, followed = sys.argv[5].split(","), sys.argv[6].split(",")
    output.mkdir(parents=True, exist_ok=True)
    binaries = {name: bin_dir / name for name in (*arms, "client", "tracer")}
    places, env = apart.placements(sorted(os.sched_getaffinity(0))), dict(os.environ)
    print(json.dumps(dict(kind="places", places=places[2])), flush=True)
    capacity = {}
    for clients in (16, 64, 256, 1024):
        found = {arm: [] for arm in arms if arm != "same"}
        for repetition in range(1, 4):
            for arm in list(found)[::1 if repetition % 2 else -1]:
                row = take(arm, clients, repetition, apart.options(places, 2, "calibration", clients), binaries, output, env)
                print(json.dumps(dict(kind="calibration", **row)), flush=True)
                found[arm].append(row["rps"])
        capacity[clients] = min(statistics.median(values) for values in found.values())
    failed = 0
    for repetition in range(1, repetitions + 1):
        for number, (clients, share, polls) in enumerate(CELLS):
            order = [arms[(position + repetition + number + runner) % len(arms)] for position in range(len(arms))]
            for arm in order[::1 if (repetition + number) % 2 else -1]:
                kind = f"{'s' if polls else 'e'}-{share}"
                row = take(arm, clients, repetition, dict(apart.options(places, 2, kind, clients, offered_share=share, rate=int(capacity[clients] * share / 100)), spin=polls), binaries, output, env)
                failed += row["status"] != "passed"
                print(json.dumps(dict(kind="sample", share=share, polls=polls, **row)), flush=True)
    run.request_phase = wake.traced_phase
    for repetition in range(1, 3):
        for cell in TRACED:
            for arm in followed[::1 if (repetition + runner) % 2 else -1]:
                share, polls = int(cell[:-1]), cell[-1] == "s"
                row = wake.take(arm, cell, repetition, dict(apart.options(places, 2, f"traced-{cell}", 64, offered_share=share, rate=int(capacity[64] * share / 100)), spin=polls), binaries, output, env, True)
                failed += row["status"] != "passed"
                print(json.dumps(dict(kind="traced", **row)), flush=True)
    print(json.dumps(dict(kind="end", failed=failed)), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

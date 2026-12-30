"""Compare the servers of apart175.py with a client that never sleeps, so that every server gets its requests on schedule.

The rates come from a calibration with the official client, as in apart175.py. A second part shows what the receive times cost
each client. Arguments: directory with the binaries, output directory, placement, repetitions, number of this runner."""
import json, os, shutil, statistics, subprocess, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "benchmarks"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import apart
import apart175 as shared
import run

QUANTILES = ("p50", "p90", "p99", "p99.9", "max")
# The binary, and whether the client asks for receive times. The two variants come from variants176.py.
MODES = {"go-plain": ("client", False), "go-stamped": ("client", True), "go-quiet": ("client-quiet", True), "go-raw": ("client-raw", True),
         "exact-plain": ("exact", False), "exact-stamped": ("exact", True)}
MODE_CLIENTS, MODE_SHARE = 64, 65  # The cell in which benchmarks/apart.py compares the client with and without receive times.


def ran(pid):
    """CPU time of all threads in nanoseconds."""
    total = 0
    for task in os.listdir(f"/proc/{pid}/task"):
        with open(f"/proc/{pid}/task/{task}/schedstat") as stat:
            total += int(stat.read().split()[0])
    return total


def exact(arm, clients, rate, is_stamped, places, binaries, output, is_even=False):
    """One sample with the client that never sleeps."""
    # As in apart175.py, a fresh copy, because a file that stays keeps the same memory pages for the whole job.
    fresh = output / "server"
    shutil.copyfile(binaries[arm], fresh)
    fresh.chmod(0o755)
    env = dict(os.environ, GOMAXPROCS=str(len(os.sched_getaffinity(0))))
    result = dict(server=arm, clients=clients, rate=rate)
    with tempfile.TemporaryFile("w+") as out:
        command, server_env = run.pinned([str(fresh)], env, places["server"])
        server = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=out, env=server_env)
        try:
            limit = time.monotonic() + 10
            while True:
                out.seek(0)
                line = out.read()
                if line.endswith("\n"):
                    break
                if server.poll() is not None or time.monotonic() > limit:
                    raise RuntimeError(f"the server is not ready: {server.returncode}")
                time.sleep(0.005)
            port = line.split()[1]

            def load(requests):
                command = [binaries["exact"], port, clients, run.RATE_BATCH, rate, requests, len(places["client"]), int(is_stamped), int(is_even)]
                command, client_env = run.pinned([str(part) for part in command], env, places["client"])
                done = subprocess.run(command, capture_output=True, text=True, env=client_env, timeout=60)
                if done.returncode:
                    raise RuntimeError(f"client: {done.returncode} {done.stderr.strip()}")
                return json.loads(done.stdout)

            load(max(clients * 8, rate // 8))
            stolen, before, switches = shared.cpu_times(), ran(server.pid), run.context_switches(server.pid)
            row = load(min(apart.REQUESTS, clients * apart.MAX_REQUESTS_PER_CLIENT))
            count, after, switched = row["requests"], ran(server.pid), run.context_switches(server.pid)
            times = shared.cpu_times()
            result.update(requests=count, connections=row["connections"], blocked=row["blocked"], rps=row["rps"], drift_ns=row["drift_ns"],
                          server_cpu_us_per_request=round((after - before) / count / 1000, 4), switches=round((switched["value"] - switches["value"]) / count, 4),
                          stolen=max(round((times[cpu][1] - stolen[cpu][1]) / max(times[cpu][2] - stolen[cpu][2], 1), 4) for cpu in times))
            for name in ("due", "scheduled", "server", "seen", "late", "dial", "first", "kept"):
                result.update({f"{name}_{label}_us": round(1000 * value, 3) for label, value in zip(QUANTILES, row[f"{name}_ms"])})
        finally:
            server.stdin.close()
            server.wait(timeout=60)
    if server.returncode:
        raise RuntimeError(f"the server ended with {server.returncode}")
    fresh.unlink()
    return result


def official(binary, arm, clients, share, rate, arrivals, repetition, placement, places, binaries, output, env):
    """One sample with the official client or one of its variants: the whole latency and its parts."""
    fresh = output / "server"
    shutil.copyfile(binaries[arm], fresh)
    fresh.chmod(0o755)
    row = run.sample(arm, "plaintext", clients, "keep-alive", repetition, {**binaries, arm: fresh, "client": binaries[binary]}, output, env,
                     shared.options(placement, places, f"{binary}-{int(arrivals)}-{share}", clients, offered_share=share, rate=rate, arrivals=arrivals))
    fresh.unlink()
    if row["status"] != "passed":
        raise RuntimeError(f"{binary}: {row['reason']}")
    raw = json.loads((output / row["logs"] / "measurement.json").read_bytes())
    resources = run.latency_metrics(row)
    rest = [total - blocked - late - dial for total, blocked, late, dial in zip(raw["latency_ns"], raw["blocked_ns"], raw["late_ns"], raw["dial_ns"])]
    result = dict(server=arm, clients=clients, rate=rate, **{name: round(resources[name], 4) for name in (
        "server_cpu_us_per_request", "client_cpu_us_per_request", "server_switches_per_request") if resources[name] is not None})
    parts = [("latency", raw["latency_ns"]), ("late", raw["late_ns"]), ("exchange", rest)]
    if binary == "client" and arrivals:
        parts.append(("server", raw["arrival_ns"]))
    for name, values in parts:
        ordered = sorted(values)
        result.update({f"{name}_{label}_us": apart.quantile(ordered, permille) for label, permille in (("p10", 100), ("p50", 500), ("p90", 900), ("p99", 990), ("p99.9", 999))})
    shutil.rmtree(output / row["logs"])
    return result


def main():
    bin_dir, output, placement, repetitions, runner = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
    output.mkdir(parents=True, exist_ok=True)
    arms = shared.ARMS[placement]
    binaries = {name: bin_dir / name for name in (*arms, "client", "client-quiet", "client-raw", "exact")}
    cpus = sorted(os.sched_getaffinity(0))
    split = run.placements(cpus)["split"]
    places = {"apart": apart.placement(cpus), "split": {"server": split["server"], "idle": [], "client": split["client"]}}[placement]
    env = dict(os.environ, GOMAXPROCS=str(len(cpus)))
    print(json.dumps(dict(kind="places", placement=placement, places=places,
                          binaries={name: value["sha256"] for name, value in run.binary_identity(binaries).items()})), flush=True)
    found = {}
    for repetition in range(1, apart.CALIBRATIONS + 1):
        for clients in apart.CLIENTS:
            for arm in shared.CALIBRATED if repetition % 2 else shared.CALIBRATED[::-1]:
                row = shared.take(arm, clients, repetition, shared.options(placement, places, "calibration", clients), binaries, output, env)
                print(json.dumps(dict(kind="calibration", **row)), flush=True)
                if row["status"] != "passed":
                    return 1
                found.setdefault(clients, {}).setdefault(arm, []).append(row["rps"])
    capacities = {clients: min(statistics.median(values) for values in by_arm.values()) for clients, by_arm in found.items()}
    cells = [(clients, share) for clients in apart.CLIENTS for share in apart.SHARES]
    failed = 0

    def note(kind, repetition, share, names, take):
        """Take the samples of one row and print them. A sample that fails is counted and does not stop the job."""
        nonlocal failed
        for name in names:
            try:
                row = dict(status="passed", **take(name))
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                failed, row = failed + 1, dict(status="failed", reason=str(error)[:300], server=name)
            print(json.dumps(dict(kind=kind, repetition=repetition + 1, share=share, **row)), flush=True)

    for repetition in range(repetitions):
        for number, (clients, share) in enumerate(cells):
            rate = int(capacities[clients] * share / 100)
            note("exact", repetition, share, shared.balanced(arms, runner * repetitions + repetition + number),
                 lambda arm: exact(arm, clients, rate, True, places, binaries, output))
        rate = int(capacities[MODE_CLIENTS] * MODE_SHARE / 100)

        def by_mode(mode):
            binary, is_stamped = MODES[mode]
            if binary == "exact":
                return dict(exact("base", MODE_CLIENTS, rate, is_stamped, places, binaries, output), mode=mode)
            return dict(official(binary, "base", MODE_CLIENTS, MODE_SHARE, rate, is_stamped, repetition + 1, placement, places, binaries, output, env), mode=mode)

        note("mode", repetition, MODE_SHARE, shared.balanced(list(MODES), runner * repetitions + repetition), by_mode)
    print(json.dumps(dict(kind="end", failed=failed)), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

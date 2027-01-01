"""Does the P99.9 loss with one sleeping request in 10,000 last, or does it belong to the first seconds of a server?
Each sample starts a server, warms it up like benchmarks/run.py, and then sends the load of the cell own-1 of repeat827.py several times in a row
without a restart. Arguments: directory with the binaries, output directory, part (one or two), number of this runner."""
import collections, glob, hashlib, json, os, shutil, statistics, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repeat827 as repeat

run, apart = repeat.run, repeat.apart
SERVERS = ("release", "release-copy", "both", "seen")
PHASES, CLIENTS, PER_CLIENT, REPETITIONS, LATE_NS = 5, 64, 4096, 10, 200_000


def spent(pid):
    """The CPU time of all threads in ns, and their context switches."""
    time_ns = sum(int(Path(name).read_text().split()[0]) for name in glob.glob(f"/proc/{pid}/task/*/schedstat"))
    return time_ns, run.context_switches(pid)["value"]


def episodes(wire, rate):
    """Groups of late requests in the order of their due times: when each group begins, in ms, and how many it has."""
    found, last = [], -10**9
    for place in range(len(wire)):
        request, client = divmod(place, CLIENTS)
        if wire[client * PER_CLIENT + request] <= LATE_NS:
            continue
        if place - last > CLIENTS:
            found.append([round(1000 * place / rate), 0])
        found[-1][1] += 1
        last = place
    return found


def describe(path, rate, before, after):
    raw = json.loads(path.read_bytes())
    count = CLIENTS * PER_CLIENT
    if raw["errors"] or len(raw["wire_ns"]) != count:
        raise RuntimeError(f"{len(raw['errors'])} errors, {len(raw['wire_ns'])} requests")
    ordered, late = sorted(raw["wire_ns"]), sorted(raw["late_ns"])
    groups = episodes(raw["wire_ns"], rate)
    return dict(p50=apart.quantile(ordered, 500), p99=apart.quantile(ordered, 990), p999=apart.quantile(ordered, 999), late_p99=apart.quantile(late, 990),
                over=sum(value > LATE_NS for value in ordered), slow=sum(value > 1_000_000 for value in ordered), groups=len(groups), big=[group for group in groups if group[1] >= 10],
                cpu_us=(after[0] - before[0]) / 1000 / count, switches=(after[1] - before[1]) / count,
                met=count * 1e9 / raw["elapsed_ns"] / rate)


def take(arm, rate, binaries, places, output, env):
    logs = output / "logs"
    shutil.rmtree(logs, ignore_errors=True)
    logs.mkdir()
    fresh = output / "server"
    shutil.copyfile(binaries[f"slow-{arm}"], fresh)
    fresh.chmod(0o755)
    command, server_env = run.pinned([fresh, *repeat.SLOW["own-1"][3]], env, places["server"])
    client, client_env = run.pinned([binaries["client"], "-workload", "plaintext", "-clients", str(CLIENTS), "-requests", str(PER_CLIENT), "-batch", str(run.RATE_BATCH),
                                     "-stagger", "0ms", "-rate", str(rate), "-spin"], env, places["client"])
    marks = []
    with (logs / "out").open("w") as out, (logs / "err").open("w") as err:
        server = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=out, stderr=err, env=server_env)
        try:
            port = repeat.plain_port(server, logs / "out")
            for phase, clients, count in (("readiness", 1, 1), ("warmup", CLIENTS, 1024 // CLIENTS)):
                report, _ = run.request_phase(binaries["client"], port, "plaintext", clients, count, 1 if phase == "readiness" else run.RATE_BATCH, logs, phase, env, cpus=places["client"])
                if report["status"] != "passed":
                    raise RuntimeError(f"{phase} failed")
            for phase in range(PHASES):
                with (logs / f"{phase}.json").open("w") as answer:
                    before = spent(server.pid)
                    subprocess.run([*client, "-port", str(port)], stdout=answer, stderr=err, env=client_env, timeout=60, check=True)
                    marks.append((before, spent(server.pid)))
        finally:
            server.stdin.close()
            code = server.wait(timeout=30)
    if code:
        raise RuntimeError(f"the server ended with {code}")
    return [describe(logs / f"{phase}.json", rate, *mark) for phase, mark in enumerate(marks)]


def main():
    bin_dir, output, part, runner = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3], int(sys.argv[4])
    output.mkdir(parents=True)
    run.await_port, run.cpu_snapshot = repeat.await_port, repeat.cpu_snapshot
    env, places = dict(os.environ), apart.placements(sorted(os.sched_getaffinity(0)))
    names = [name for name in SERVERS if not name.endswith("-copy")]
    binaries = {arm: bin_dir / arm.removesuffix("-copy") for arm in (*SERVERS, "axum")}
    binaries.update({f"slow-{arm}": bin_dir / f"slow-{arm.removesuffix('-copy')}" for arm in SERVERS}, client=bin_dir / "client")
    print(json.dumps(dict(kind="places", part=part, runner=runner, kernel=os.uname().release, places=places[repeat.NUMBERS[part]],
                          binaries={name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in binaries.items() if path.exists()})), flush=True)
    cell, capacity = repeat.Cell("capacity", CLIENTS, None, repeat.KEEP, True, None), collections.defaultdict(list)
    for repetition in range(1, 5):
        for arm in (("release", "axum") if repetition % 2 else ("axum", "release")):
            row = repeat.take(arm, cell, repetition, repeat.options(part, cell, places, "calibration", False), binaries, output, env)
            print(json.dumps(dict(kind="capacity", **row)), flush=True)
            capacity[arm].append(row["rps"])
    rate = int(min(statistics.median(values) for values in capacity.values()) / 2)
    for repetition in range(1, REPETITIONS + 1):
        for arm in repeat.balanced(SERVERS, runner + repetition):
            started = time.monotonic()
            phases = take(arm, rate, binaries, places[repeat.NUMBERS[part]], output, env)
            print(json.dumps(dict(kind="long", server=arm, repetition=repetition, rate=rate, seconds=round(time.monotonic() - started, 1), phases=phases)), flush=True)
    print(json.dumps(dict(kind="end")), flush=True)


if __name__ == "__main__":
    main()

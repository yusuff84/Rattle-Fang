"""Compare the release, both steps of #827, the first step alone and Axum at equal rates, in ordinary and in adverse cells.

Every server has a byte-identical copy in every cell. In a repetition the servers of a cell run next to each other. On each runner every
server has each place in this order equally often, and follows each other one equally often.
The client and the checks are those of benchmarks/run.py and benchmarks/apart.py.
Arguments: directory with the binaries, output directory, part (one, two, three or four), number of this runner, the groups of cells unless all
of them run, and `smoke` for a short trial."""
import collections, glob, hashlib, json, os, shutil, socket, statistics, subprocess, sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "benchmarks"))
import apart
import run

# The first step does nothing with two and more CPUs, except for what the pull request #552 does.
SERVERS = {"one": ("release", "first", "both", "axum"), "two": ("release", "both", "axum"), "three": ("release", "both", "axum"), "four": ("release", "both", "axum")}
NUMBERS = {"one": 1, "two": 2, "three": 3}  # Server CPUs that the client does not use.
CALIBRATED = ("release", "axum")  # The slower of the two sets the rates of a cell.
CALIBRATIONS = 4
Cell = collections.namedtuple("Cell", "group clients share mode polls side")
KEEP, NEW = "keep-alive", "new-tcp"
# Slow work beside the measured requests: seconds between two of its requests, clients that send them, their path, and the options of the server.
SLOW = {
    "rare-1": (0.3, 1, "/json", ("--wait-ms=1", "--mixed")),  # A handler of another path sleeps for 1 ms.
    "steady-100": (0, 16, "/json", ("--wait-ms=100", "--mixed")),  # 16 requests at a time sleep for 100 ms each.
    "own-1": (None, 0, None, ("--spin-us=1000", "--spin-every=10000", "--sleep")),  # One in 10,000 of the measured requests sleeps for 1 ms.
    "large": (0.01, 1, "/large", ("--large",)),  # 100 responses of 256 KiB per second.
}
# P99 varies more at high load. All numbers are multiples of the servers in a cell, which balances their order on every runner.
REPETITIONS = {"one": {50: 8, 65: 8, 80: 16}, "two": {50: 6, 65: 18, 80: 24}, "three": {50: 6, 80: 12}, "four": {50: 6, 80: 12}}
SLOW_REPETITIONS = {"one": 18, "two": 16}
# In the first seconds the server learns how slow its handlers are, and every sample starts a new server. So the load of this cell runs several
# times in a row on the same server. The first part is a cell of its own, and the last three are the other one.
LONG, PARTS, LATER, LONG_REPETITIONS = "own-1", 5, slice(2, 5), 12
# The release without a loss, with 10 µs more on each request, and with 200 µs more on every 50th, like in benchmarks/apart.py.
CONTROLS = {"none": ("--spin-us=1", "--spin-every=1000000000"), "all": ("--spin-us=10",), "tail": ("--spin-us=200", "--spin-every=50")}
CONTROL_SHARE, CONTROL_REPETITIONS = 20, 6
SIZES = {"slow": 2 * run.RATE_REQUESTS, "new": run.RATE_REQUESTS // 2, "busy": run.RATE_REQUESTS // 2}  # Slow work is rare. The other two serve fewer requests per second.


def cells(part):
    if part == "four":
        # Server and client share the four CPUs, and the client sleeps.
        return [Cell("shared", clients, share, mode, False, None) for mode in (KEEP, NEW) for clients in (64, 1024) for share in (50, 80)]
    if part == "three":
        # Only one CPU is left for the client, so the shares are those of what the client can send.
        return [Cell("reused" if mode == KEEP else "new", clients, share, mode, True, None) for mode in (KEEP, NEW) for clients in (64, 1024) for share in (50, 80)] + [Cell("busy", clients, 50, KEEP, True, "neighbor") for clients in (64, 1024)]
    result = [Cell("reused", clients, share, KEEP, True, None) for clients in (16, 64, 256, 1024) for share in (50, 65, 80)]
    result += [Cell("new", clients, share, NEW, True, None) for clients in (64, 1024) for share in (50, 80)]
    result += [Cell("sleeping", clients, share, KEEP, False, None) for clients in (64, 1024) for share in (50, 80)]
    result += [Cell("slow", 64, 50, KEEP, True, side) for side in SLOW]
    result += [Cell("busy", clients, share, KEEP, True, "neighbor") for clients in (64, 1024) for share in (50, 80)]
    return result + [Cell("control", 16, CONTROL_SHARE, KEEP, True, loss) for loss in CONTROLS if part == "one"]


def repetitions(part, cell):
    if cell.group == "control":
        return CONTROL_REPETITIONS
    return LONG_REPETITIONS if cell.side == LONG else SLOW_REPETITIONS[part] if cell.group == "slow" else REPETITIONS[part][cell.share]


def servers(part, cell):
    """Each server and its copy. Axum has no comparable handler that blocks, so the cells with slow handlers compare the versions of Fang only."""
    if cell.group == "control":
        return ["release"]
    names = [name for name in SERVERS[part] if not (cell.group == "slow" and name == "axum") and not (cell.group == "capacity" and cell.side and name not in CALIBRATED)]
    return [arm for name in names for arm in (name, f"{name}-copy")]


def balanced(names, row):
    """A Williams design for an even number of names: over len(names) rows each name has every position once and directly
    follows every other name once."""
    n = len(names)
    first, low, high = [0], 1, n - 1
    while len(first) < n:
        first.append(low if len(first) % 2 else high)
        low, high = (low + 1, high) if len(first) % 2 == 0 else (low, high - 1)
    return [names[(x + row) % n] for x in first]


class Side:
    """The load next to the measured one. It runs from right before until right after the timed client."""

    def __init__(self, kind, places):
        self.kind, self.places, self.port, self.running, self.count = kind, places, None, None, 0

    def start(self):
        if self.kind == "neighbor":
            self.running = [subprocess.Popen(["taskset", "-c", str(cpu), "sh", "-c", "while :; do :; done"]) for cpu in self.places["server"]]
        elif self.kind:
            pause, clients = SLOW[self.kind][:2]
            self.ended, self.counts = threading.Event(), [0] * clients
            self.running = [threading.Thread(target=self.ask, args=(number, pause)) for number in range(clients)]
            for thread in self.running:
                thread.start()
        if self.kind:
            time.sleep(0.3)

    def ask(self, number, pause):
        os.sched_setaffinity(0, self.places["client"])  # Only this thread.
        while not self.ended.wait(pause) if pause else not self.ended.is_set():
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as wire:
                wire.sendall(f"GET {SLOW[self.kind][2]} HTTP/1.0\r\n\r\n".encode())
                answer = b""
                while part := wire.recv(4096):
                    answer += part
            if not answer.startswith(b"HTTP/1.0 200 "):
                raise RuntimeError(answer[:80])
            self.counts[number] += 1

    def stop(self):
        if self.kind == "neighbor":
            for process in self.running or ():
                process.kill()
                process.wait()
        elif self.kind and self.running:
            self.ended.set()
            for thread in self.running:
                thread.join()
            self.count = sum(self.counts)
        self.running = None


side = None
plain_port, plain_snapshot, plain_phase = run.await_port, run.cpu_snapshot, run.request_phase


def await_port(server, stdout):
    side.port = plain_port(server, stdout)
    return side.port


def cpu_snapshot(pid):
    """The harness calls this right before and right after the client of a measurement. The side load is no part of the CPU time of the server or the client."""
    if side.running is None and not side.count:
        side.start()
        return plain_snapshot(pid)
    result = plain_snapshot(pid)
    side.stop()
    return result


def quantiles(prefix, values):
    ordered = sorted(values)
    return {f"{prefix}_{name}_us": round(apart.quantile(ordered, permille), 3) for name, permille in (("p50", 500), ("p99", 990), ("p99.9", 999))} if ordered else {}


def take(arm, cell, repetition, diagnostic, binaries, output, env):
    global side
    name = arm.removesuffix("-copy")
    fresh = output / "server"  # A file that stays keeps the same memory pages for the whole job, which gives one server the same small advantage in every round.
    shutil.copyfile(binaries[f"slow-{arm}" if cell.group in ("slow", "control") else arm], fresh)
    fresh.chmod(0o755)
    if cell.group in ("slow", "control"):
        diagnostic = dict(diagnostic, server_options=list(SLOW[cell.side][3] if cell.group == "slow" else CONTROLS[cell.side]))
    side = Side(None if cell.group == "control" else cell.side, diagnostic["cpus"])
    started = time.monotonic()
    try:
        row = run.sample(arm, "plaintext", cell.clients, cell.mode, repetition, {**binaries, arm: fresh}, output, env, diagnostic)
    finally:
        side.stop()
    fresh.unlink()
    logs = output / row["logs"]
    result = dict(server=name, copy=arm != name, **cell._asdict(), repetition=repetition, rate=diagnostic.get("rate"), status=row["status"], reason=row["reason"])
    if row["status"] == "passed":
        measurement, resources = row["measurement"], run.latency_metrics(row)
        result.update(rps=round(measurement["requests_per_second"]), slow_requests=side.count, **{key: round(resources[key], 4) for key in (
            "server_cpu_us_per_request", "client_cpu_us_per_request", "server_switches_per_request", "server_peak_rss_mib") if resources[key] is not None})
        if "rate" in diagnostic:
            raw, load = json.loads((logs / "measurement.json").read_bytes()), measurement["load"]
            times = apart.request_times(raw, cell.clients, diagnostic["rate"])
            result.update({key: round(value, 3) for key, value in times.items()})
            result.update(quantiles("first", [time for time, dial in zip(raw["wire_ns"], raw["dial_ns"]) if dial]))
            result.update(quantiles("open", [time for time, dial in zip(raw["wire_ns"], raw["dial_ns"]) if not dial]))
            result.update(late_p99_us=round(1000 * load["late_p99_ms"], 3), rate_met=load["rate_met"], client_limits=load["client_limits"])
    shutil.rmtree(logs, ignore_errors=True)
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


def spent(pid):
    """The CPU time of all threads in µs, and their context switches."""
    return sum(int(Path(name).read_text().split()[0]) for name in glob.glob(f"/proc/{pid}/task/*/schedstat")) / 1000, run.context_switches(pid)["value"]


def describe(path, clients, rate, client_cpus, before, after, peak):
    raw = json.loads(path.read_bytes())
    count = len(raw["latency_ns"])
    if raw["errors"] or any(len(raw[name]) != count for name in ("wire_ns", "dial_ns", "late_ns")):
        raise RuntimeError(f"{len(raw['errors'])} errors, {count} requests")
    load = run.rate_metrics(raw, rate, client_cpus, True, clients=clients)
    return count, dict(apart.request_times(raw, clients, rate), rps=count * 1e9 / raw["elapsed_ns"], late_p99_us=1000 * load["late_p99_ms"],
                       server_cpu_us_per_request=(after[0] - before[0]) / count, server_switches_per_request=(after[1] - before[1]) / count,
                       client_cpu_us_per_request=raw["cpu_ns"] / 1000 / count, server_peak_rss_mib=peak), load


def take_long(arm, cell, repetition, diagnostic, binaries, output, env):
    """Like take, but the same server gets the load of the cell several times in a row. Returns the first part and the later ones as two cells."""
    name, started, logs, fresh = arm.removesuffix("-copy"), time.monotonic(), output / "long", output / "server"
    base = dict(server=name, copy=arm != name, **cell._asdict(), repetition=repetition, rate=diagnostic["rate"], status="passed", reason=None, slow_requests=0)
    places, per_client = diagnostic["cpus"], diagnostic["requests"] // cell.clients
    shutil.rmtree(logs, ignore_errors=True)
    logs.mkdir()
    shutil.copyfile(binaries[f"slow-{arm}"], fresh)
    fresh.chmod(0o755)
    command, server_env = run.pinned([fresh, *SLOW[cell.side][3]], env, places["server"])
    client, client_env = run.pinned([binaries["client"], "-workload", "plaintext", "-clients", str(cell.clients), "-requests", str(per_client), "-batch", str(diagnostic["batch"]),
                                     "-stagger", "0ms", "-rate", str(diagnostic["rate"]), *(["-spin"] if cell.polls else [])], env, places["client"])
    marks, rows = [], []
    try:
        with (logs / "out").open("w") as out, (logs / "err").open("w") as err:
            server = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=out, stderr=err, env=server_env)
            try:
                port = plain_port(server, logs / "out")
                for phase, clients, count, batch in (("readiness", 1, 1, 1), ("warmup", cell.clients, max(4, 1024 // cell.clients), diagnostic["batch"])):
                    if plain_phase(binaries["client"], port, "plaintext", clients, count, batch, logs, phase, env, cpus=places["client"])[0]["status"] != "passed":
                        raise RuntimeError(f"{phase} failed")
                for part in range(PARTS):
                    with (logs / f"{part}.json").open("w") as answer:
                        before = spent(server.pid)
                        subprocess.run([*client, "-port", str(port)], stdout=answer, stderr=err, env=client_env, timeout=run.CLIENT_TIMEOUT, check=True)
                        marks.append((before, spent(server.pid), run.peak_rss(server.pid)["value"] / 2**20))
            finally:
                server.stdin.close()
                try:
                    code = server.wait(timeout=run.SERVER_TIMEOUT)
                except subprocess.TimeoutExpired:
                    server.kill()
                    code = server.wait()
        if code:
            raise RuntimeError(f"the server ended with {code}")
        parts = [describe(logs / f"{part}.json", cell.clients, diagnostic["rate"], len(places["client"]), *mark) for part, mark in enumerate(marks)]
        for side, chosen in ((cell.side, parts[:1]), (f"{cell.side}-later", parts[LATER])):
            values = {key: round(statistics.fmean(found[key] for _, found, _ in chosen), 4) for key in chosen[0][1]}
            limits = sorted({limit for _, _, load in chosen for limit in load["client_limits"]})
            rows.append(dict(base, side=side, **values, rate_met=all(load["rate_met"] for _, _, load in chosen), client_limits=limits))
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as error:
        rows = [dict(base, side=side, status="failed", reason=f"{type(error).__name__}: {error}"[:300]) for side in (cell.side, f"{cell.side}-later")]
    fresh.unlink()
    shutil.rmtree(logs, ignore_errors=True)
    for row in rows:
        row["seconds"] = round(time.monotonic() - started, 2)
    return rows


def options(part, cell, places, variant, smoke, **rest):
    if part == "four":
        plain = run.rate_options(places, "shared", variant, **rest)
    else:
        plain = apart.options(places, NUMBERS[part], variant, cell.clients, **rest)
    size = "busy" if cell.side == "neighbor" else "new" if cell.mode == NEW else cell.group
    requests = min(SIZES.get(size, run.RATE_REQUESTS), cell.clients * apart.MAX_REQUESTS_PER_CLIENT)
    if smoke:
        requests //= 8
    return dict(plain, spin=cell.polls, requests=requests, batch=1 if cell.mode == NEW else run.RATE_BATCH)


def main():
    bin_dir, output, part, runner, smoke = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3], int(sys.argv[4]), "smoke" in sys.argv[5:]
    groups = [name for name in sys.argv[5:] if name != "smoke"]
    output.mkdir(parents=True, exist_ok=True)
    run.await_port, run.cpu_snapshot = await_port, cpu_snapshot
    names = SERVERS[part]
    binaries = {arm: bin_dir / name for name in names for arm in (name, f"{name}-copy")}
    binaries.update({f"slow-{arm}": bin_dir / f"slow-{name}" for name in names if name != "axum" for arm in (name, f"{name}-copy")}, client=bin_dir / "client")
    cpus, env = sorted(os.sched_getaffinity(0)), dict(os.environ)
    places = run.placements(cpus) if part == "four" else apart.placements(cpus)
    if part == "three":  # The client gets the place of a server with one CPU, and the server all others.
        single = places[1]
        places[3] = {"server": sorted(single["client"] + single["idle"]), "idle": [], "client": single["server"]}
    print(json.dumps(dict(kind="places", part=part, runner=runner, kernel=os.uname().release, places=places["shared"] if part == "four" else places[NUMBERS[part]],
                          binaries={name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in binaries.items()})), flush=True)
    plan, failed, capacity = [cell for cell in cells(part) if not groups or cell.group in groups], 0, {}
    # A rate belongs to the clients, the mode, how the client waits, and the neighbor. Slow handlers use the rate of the same cell without them.
    kinds = list(dict.fromkeys((cell.clients, cell.mode, cell.polls, cell.side if cell.side == "neighbor" else None) for cell in plan))
    for repetition in range(1, (1 if smoke else CALIBRATIONS) + 1):
        for number, kind in enumerate(kinds):
            cell = Cell("capacity", kind[0], None, *kind[1:])
            for arm in balanced(servers(part, cell), runner * CALIBRATIONS + repetition + number):
                row = take(arm, cell, repetition, options(part, cell, places, "calibration", smoke), binaries, output, env)
                failed += row["status"] != "passed"
                print(json.dumps(dict(kind="capacity", **row)), flush=True)
                if row["status"] == "passed" and row["server"] in CALIBRATED:
                    capacity.setdefault(kind, {}).setdefault(row["server"], []).append(row["rps"])
    rates = {kind: min(statistics.median(values) for values in found.values()) for kind, found in capacity.items()}
    # The repetitions of a cell are spread evenly over the time of the job.
    counts = [1 if smoke else repetitions(part, cell) for cell in plan]
    for _, number, repetition in sorted(((2 * repetition - 1) / count, number, repetition) for number, count in enumerate(counts) for repetition in range(1, count + 1)):
        cell = plan[number]
        rate = int(rates[cell.clients, cell.mode, cell.polls, cell.side if cell.side == "neighbor" else None] * cell.share / 100)
        arms = servers(part, cell)
        for arm in balanced(arms, runner * counts[number] + repetition + number) if len(arms) > 1 else arms:
            plan_of_cell = options(part, cell, places, f"rate-{cell.group}-{cell.side}-{cell.share}", smoke, offered_share=cell.share, rate=rate)
            rows = take_long(arm, cell, repetition, plan_of_cell, binaries, output, env) if cell.side == LONG else [take(arm, cell, repetition, plan_of_cell, binaries, output, env)]
            for row in rows:
                failed += row["status"] != "passed"
                print(json.dumps(dict(kind="sample", **row)), flush=True)
    print(json.dumps(dict(kind="end", failed=failed)), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

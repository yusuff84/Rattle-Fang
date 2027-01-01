"""Compare the release, both steps of #827, the first step alone and Axum at equal rates, in ordinary and in adverse cells.

Every server has a byte-identical copy in every cell. In a repetition the servers of a cell run next to each other, in a balanced order.
The client and the checks are those of benchmarks/run.py and benchmarks/apart.py.
Arguments: directory with the binaries, output directory, part (one, two, three or four), number of this runner, the groups of cells unless all
of them run, and `smoke` for a short trial."""
import collections, hashlib, json, os, shutil, socket, statistics, subprocess, sys, threading, time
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
REPETITIONS = {50: 6, 65: 8, 80: 12}  # P99 varies more at high load.
SLOW_REPETITIONS = 8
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
    return result


def servers(part, cell):
    """Each server and its copy. Axum has no comparable handler that blocks, so the cells with slow handlers compare the versions of Fang only."""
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
plain_port, plain_snapshot = run.await_port, run.cpu_snapshot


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
    shutil.copyfile(binaries[f"slow-{arm}" if cell.group == "slow" else arm], fresh)
    fresh.chmod(0o755)
    if cell.group == "slow":
        diagnostic = dict(diagnostic, server_options=list(SLOW[cell.side][3]))
    side = Side(cell.side, diagnostic["cpus"])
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
    # Diagnosis: number of counts by kind of calls, number of workers and percent of one CPU.
    lines = (logs / "server.stdout.log").read_text().splitlines() if (logs / "server.stdout.log").is_file() else []
    for word in ("busy", "caught", "limits"):
        result[word] = [[int(n) for n in line.split()[1:]] for line in lines if line.startswith(word + " ")]
    shutil.rmtree(logs, ignore_errors=True)
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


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
    counts = [1 if smoke else SLOW_REPETITIONS if cell.group == "slow" else REPETITIONS[cell.share] for cell in plan]
    for _, number, repetition in sorted(((2 * repetition - 1) / count, number, repetition) for number, count in enumerate(counts) for repetition in range(1, count + 1)):
        cell = plan[number]
        rate = int(rates[cell.clients, cell.mode, cell.polls, cell.side if cell.side == "neighbor" else None] * cell.share / 100)
        for arm in balanced(servers(part, cell), runner * counts[number] + repetition + number):
            row = take(arm, cell, repetition, options(part, cell, places, f"rate-{cell.group}-{cell.side}-{cell.share}", smoke, offered_share=cell.share, rate=rate), binaries, output, env)
            failed += row["status"] != "passed"
            print(json.dumps(dict(kind="sample", **row)), flush=True)
    print(json.dumps(dict(kind="end", failed=failed)), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

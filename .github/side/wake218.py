"""Follow single requests of 64 clients on open connections, with the server and the client on different cores: does the wait for a server thread
that the send of the client wakes explain the P99 of Fang against Axum? (#800, from #757)

The harness, the placement, the rates and the client are those of benchmarks/apart.py. Every sample runs once with the tracer and once without.
Arguments: directory with the binaries, output directory, repetitions, number of this runner, then optional shares like 50s,65e (s: the client polls, e: it sleeps)."""
import array, bisect, gzip, json, os, shutil, statistics, struct, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "benchmarks"))
import apart
import run

CLIENTS, SERVER_CPUS, SECOND = 64, 2, 1_000_000_000
ARMS = ("fang", "same", "axum")  # `same` is a copy of `fang`.
CELLS = ("50s", "65s", "80s", "50e", "65e", "80e")
# One request of the tracer: see wake.h.
RECORD = struct.Struct("<9Q4I4B4x")
SENT, LEFT, ARRIVED, WAKING, RUNNING, READ, ANSWERED, RETURNED, RECEIVED, PORT, WOKEN, READER, WRITER, WAKES, FROM_IDLE, CLIENT_CPU, SERVER_CPU = range(17)
# The parts of a request on the wire, in order. Their sum is the time from the send of the client to the end of its check.
STAGES = ("send", "claim", "serve", "return", "read", "check")
tracer = None  # The path of the tracer while a sample is traced.
plain_phase = run.request_phase


def traced_phase(client, port, workload, clients, per_client, batch, logs, phase, *rest, **named):
    if phase != "measurement" or tracer is None:
        return plain_phase(client, port, workload, clients, per_client, batch, logs, phase, *rest, **named)
    server = rest[1]
    process = subprocess.Popen(["sudo", str(tracer), f"{tracer}.bpf.o", str(port), str(server), str(logs / "requests.bin")],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    if process.stdout.readline() != "ready\n":
        raise RuntimeError(f"the tracer did not start: {process.wait()}")
    try:
        result = plain_phase(client, port, workload, clients, per_client, batch, logs, phase, *rest, **named)
    finally:
        process.stdin.close()
        counters = process.stdout.read()
        if process.wait(timeout=60):
            raise RuntimeError("the tracer failed")
    (logs / "tracer.json").write_text(counters)
    return result


def match(raw, records, begin, rate):
    """Give each request of the client its record by the time of its send. A connection is a port and a run of up to 64 requests. It is found by the
    times of a few sends, so that two threads which send at the same moment do not mix up their requests, and a lost record shifts nothing."""
    count = len(raw["latency_ns"])
    per_client = count // CLIENTS
    late, blocked, dial = raw["late_ns"], raw["blocked_ns"], raw["dial_ns"]
    records.sort()
    starts, lines = [record[SENT] for record in records], {}
    for record in records:
        lines.setdefault(record[PORT], []).append(record)
    times = {port: [record[SENT] for record in line] for port, line in lines.items()}
    found, gaps, unknown = [None] * count, [], 0
    for client in range(CLIENTS):
        expected = [begin + (number * CLIENTS + client) * SECOND // rate + blocked[client * per_client + number]
                    + late[client * per_client + number] + dial[client * per_client + number] for number in range(per_client)]
        firsts = [number for number in range(per_client) if not number or dial[client * per_client + number]] + [per_client]
        for first, end in zip(firsts, firsts[1:]):
            best = None
            for anchor in range(first, min(first + 3, end)):
                probe = expected[anchor:min(anchor + 8, end)]
                for index in range(bisect.bisect_left(starts, probe[0] - 1000), len(records)):
                    if starts[index] > probe[0] + 1_000_000:
                        break
                    line = times[records[index][PORT]]
                    near = [bisect.bisect_left(line, time - 1000) for time in probe]
                    distance = statistics.median(abs(line[place] - time) if place < len(line) else 10**12 for place, time in zip(near, probe))
                    if best is None or distance < best[0]:
                        best = distance, records[index][PORT]
                    if distance < 3000:
                        break
                if best is not None and best[0] < 3000:
                    break
            if best is None or best[0] > 20_000:
                unknown += 1
                continue
            line, sends = lines[best[1]], times[best[1]]
            for number in range(first, end):
                place = bisect.bisect_left(sends, expected[number] - 1000)
                # The next request of this connection waits for the response to this one.
                limit = min(expected[number] + 1_000_000, expected[number + 1] - 1000 if number + 1 < end else expected[number] + 1_000_000)
                if place < len(sends) and sends[place] <= limit:
                    found[client * per_client + number] = line[place]
                    gaps.append(sends[place] - expected[number])
    return found, gaps, unknown


def at(ordered, permille):
    return round(ordered[(len(ordered) * permille + 999) // 1000 - 1] / 1000, 3) if ordered else None


def spread(values):
    ordered = sorted(values)
    return {"p50": at(ordered, 500), "p90": at(ordered, 900), "p99": at(ordered, 990), "p99.9": at(ordered, 999), "mean": round(statistics.fmean(ordered) / 1000, 3)} if ordered else {}


def analyze(logs, rate):
    raw, counters = json.loads((logs / "measurement.json").read_bytes()), json.loads((logs / "tracer.json").read_text())
    records = list(RECORD.iter_unpack((logs / "requests.bin").read_bytes()))
    begin = counters["begin_ns"]
    found, gaps, unknown = match(raw, records, begin, rate)
    count = len(found)
    per_client = count // CLIENTS
    loops = raw["event_loops"]
    rows, tail_wire = [], []
    for index, record in enumerate(found):
        if record is None:
            continue
        client, number = divmod(index, per_client)
        due = begin + (number * CLIENTS + client) * SECOND // rate
        end = due + raw["latency_ns"][index]
        stages = (record[ARRIVED] - record[SENT], record[READ] - record[ARRIVED], record[ANSWERED] - record[READ],
                  record[RETURNED] - record[ANSWERED], record[RECEIVED] - record[RETURNED], end - record[RECEIVED])
        rows.append(dict(index=index, first=bool(raw["dial_ns"][index]), record=record, stages=stages, server=record[RETURNED] - record[SENT],
                         whole=raw["latency_ns"][index], before=raw["blocked_ns"][index] + raw["late_ns"][index] + raw["dial_ns"][index],
                         loop=client % loops, wire=raw["wire_ns"][index], late=raw["late_ns"][index]))
    result = dict(requests=count, matched=len(rows), unknown_connections=unknown, counters={k: v for k, v in counters.items() if k != "begin_ns"},
                  negative=sum(min(row["stages"]) < 0 for row in rows), gap=spread(gaps),
                  # The client takes this time from the timestamps of the kernel, without the tracer.
                  wire_minus_trace=spread([row["wire"] - row["server"] for row in rows]))
    kept = [row for row in rows if not row["first"]]
    groups = {"kept": kept, "first": [row for row in rows if row["first"]],
              "wake": [row for row in kept if row["record"][WAKING]], "none": [row for row in kept if not row["record"][WAKING]]}
    result["count"] = {name: len(part) for name, part in groups.items()}
    result["stages"] = {name: {stage: spread([row["stages"][i] for row in part]) for i, stage in enumerate(STAGES)} for name, part in groups.items() if name != "first"}
    result["server"] = {name: spread([row["server"] for row in part]) for name, part in groups.items()}
    result["whole"] = {name: spread([row["whole"] for row in part]) for name, part in groups.items()}
    woken = groups["wake"]
    ran = [row for row in woken if row["record"][RUNNING]]
    same = [row for row in ran if row["record"][READER] == row["record"][WOKEN]]
    result["woken"] = dict(
        ran=len(ran), reader=len(same), from_idle=sum(row["record"][FROM_IDLE] for row in ran), several=sum(row["record"][WAKES] > 1 for row in woken),
        delay=spread([row["record"][RUNNING] - row["record"][WAKING] for row in ran]),
        delay_idle=spread([row["record"][RUNNING] - row["record"][WAKING] for row in ran if row["record"][FROM_IDLE]]),
        delay_busy=spread([row["record"][RUNNING] - row["record"][WAKING] for row in ran if not row["record"][FROM_IDLE]]),
        run_to_read=spread([row["record"][READ] - row["record"][RUNNING] for row in same]))
    result["send_call"] = {name: spread([row["record"][LEFT] - row["record"][SENT] for row in groups[name] if row["record"][LEFT]]) for name in ("wake", "none")}
    # The slowest percent of all matched requests on open connections, by the server time and by the time since the due time.
    result["slowest"] = {}
    for name, key in (("server", lambda row: row["server"]), ("whole", lambda row: row["whole"])):
        edge = sorted(map(key, kept))[(len(kept) * 990 + 999) // 1000 - 1]
        slow = [row for row in kept if key(row) >= edge]
        part = {stage: round(statistics.fmean(row["stages"][i] for row in slow) / 1000, 3) for i, stage in enumerate(STAGES)}
        delays = [row["record"][RUNNING] - row["record"][WAKING] for row in slow if row["record"][WAKING] and row["record"][RUNNING]]
        result["slowest"][name] = dict(count=len(slow), edge_us=round(edge / 1000, 3), before=round(statistics.fmean(row["before"] for row in slow) / 1000, 3), **part,
                                       wake_share=round(sum(bool(row["record"][WAKING]) for row in slow) / len(slow), 4),
                                       # The mean over all of these requests, so requests without a wake count as zero.
                                       delay=round(sum(delays) / len(slow) / 1000, 3),
                                       longest={stage: round(sum(max(range(6), key=row["stages"].__getitem__) == i for row in slow) / len(slow), 4) for i, stage in enumerate(STAGES)})
    # Is the next send of the same client thread later after a send that woke a thread?
    after = {True: [], False: []}
    lines = {}
    for row in sorted(rows, key=lambda row: row["record"][SENT]):
        previous = lines.get(row["loop"])
        if previous is not None and not previous["first"] and not row["first"]:
            after[bool(previous["record"][WAKING])].append(row["late"])
        lines[row["loop"]] = row
    result["late_after"] = {"wake": spread(after[True]), "none": spread(after[False])}
    return result


def store(logs, folder, name):
    """Keep the records column by column, because these compress well: 64-bit times of the send, then 32-bit differences to it, then the other fields."""
    folder.mkdir(exist_ok=True)
    columns = list(zip(*sorted(RECORD.iter_unpack((logs / "requests.bin").read_bytes()))))
    names = ("sent", "left", "arrived", "waking", "running", "read", "answered", "returned", "received", "port", "woken", "reader", "writer", "wakes", "from_idle",
             "client_cpu", "server_cpu")
    with gzip.open(folder / f"{name}.requests.gz", "wb", 6) as file:
        file.write(json.dumps(dict(columns=names, count=len(columns[0]), first="int64", others="int32, times as differences to sent, -1 if there is none")).encode() + b"\n")
        file.write(array.array("q", columns[0]).tobytes())
        for number, column in enumerate(columns[1:], 1):
            values = [time - sent if time else -1 for time, sent in zip(column, columns[0])] if number < PORT else column
            file.write(array.array("i", [min(value, 2**31 - 1) for value in values]).tobytes())
    for part in ("measurement.json", "tracer.json"):
        with gzip.open(folder / f"{name}.{part}.gz", "wb", 6) as file:
            file.write((logs / part).read_bytes())


def take(arm, cell, repetition, diagnostic, binaries, output, env, traced, keep=False):
    global tracer
    fresh = output / "server"  # A file that stays keeps the same memory pages for the whole job, and so gives one server a small advantage.
    shutil.copyfile(binaries[arm], fresh)
    fresh.chmod(0o755)
    tracer = binaries["tracer"] if traced else None
    started = time.monotonic()
    row = run.sample(arm, "plaintext", CLIENTS, "keep-alive", repetition, {**binaries, arm: fresh}, output, env, diagnostic)
    tracer = None
    fresh.unlink()
    logs = output / row["logs"]
    result = dict(server=arm, cell=cell, repetition=repetition, traced=traced, rate=diagnostic.get("rate"), status=row["status"], reason=row["reason"])
    if row["status"] == "passed":
        measurement, resources = row["measurement"], run.latency_metrics(row)
        result.update(rps=round(measurement["requests_per_second"]), **{name: round(resources[name], 4) for name in (
            "server_cpu_us_per_request", "client_cpu_us_per_request", "server_switches_per_request") if resources[name] is not None})
        if "rate" in diagnostic:
            raw, load = json.loads((logs / "measurement.json").read_bytes()), measurement["load"]
            result.update({name: round(value, 3) for name, value in apart.request_times(raw, CLIENTS, diagnostic["rate"]).items()})
            kept = sorted(time for time, dial in zip(raw["wire_ns"], raw["dial_ns"]) if not dial)
            result.update(kept_p50_us=at(kept, 500), kept_p99_us=at(kept, 990), late_p99_us=round(1000 * load["late_p99_ms"], 3),
                          rate_met=load["rate_met"], client_limits=load["client_limits"], client_cpu_share=round(load["client_cpu_share"], 4))
            if traced:
                result["trace"] = analyze(logs, diagnostic["rate"])
                if keep:
                    store(logs, output.parent / "raw", f"{cell}-{repetition}-{arm}")
    shutil.rmtree(logs, ignore_errors=True)
    if logs.exists():  # The tracer runs as root, so its file belongs to root.
        subprocess.run(["sudo", "rm", "-r", str(logs)], check=True)
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


def balanced(names, row):
    """A Williams design for an even number of names: over len(names) rows each name has every position once and directly
    follows every other name once."""
    n = len(names)
    first, low, high = [0], 1, n - 1
    while len(first) < n:
        first.append(low if len(first) % 2 else high)
        low, high = (low + 1, high) if len(first) % 2 == 0 else (low, high - 1)
    return [names[(x + row) % n] for x in first]


def main():
    bin_dir, output, repetitions, runner = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), int(sys.argv[3]), int(sys.argv[4])
    cells = sys.argv[5].split(",") if len(sys.argv) > 5 else CELLS
    output.mkdir(parents=True, exist_ok=True)
    run.request_phase = traced_phase
    binaries = {name: bin_dir / name for name in (*ARMS, "slow-none", "slow-all", "client", "tracer")}
    places, env = apart.placements(sorted(os.sched_getaffinity(0))), dict(os.environ)
    print(json.dumps(dict(kind="places", places=places[SERVER_CPUS],
                          binaries={name: value["sha256"] for name, value in run.binary_identity(binaries).items()})), flush=True)

    def options(kind, polls, **rest):
        return dict(apart.options(places, SERVER_CPUS, kind, CLIENTS, **rest), spin=polls)

    found = {"fang": [], "axum": []}
    for repetition in range(1, apart.CALIBRATIONS + 1):
        for arm in list(found)[::1 if repetition % 2 else -1]:
            row = take(arm, "calibration", repetition, options("calibration", True), binaries, output, env, False)
            print(json.dumps(dict(kind="calibration", **row)), flush=True)
            if row["status"] != "passed":
                return 1
            found[arm].append(row["rps"])
    capacity, failed = min(statistics.median(values) for values in found.values()), 0
    treatments = [(arm, traced) for arm in ARMS for traced in (False, True)]
    for repetition in range(1, repetitions + 1):
        for number, cell in enumerate(cells):
            share, polls = int(cell[:-1]), cell[-1] == "s"
            for arm, traced in balanced(treatments, runner * repetitions + repetition + number):
                row = take(arm, cell, repetition, options(f"{'traced' if traced else 'plain'}-{cell}", polls, offered_share=share, rate=int(capacity * share / 100)),
                           binaries, output, env, traced, keep=repetition == 1 and arm != "same")
                failed += row["status"] != "passed"
                print(json.dumps(dict(kind="sample", **row)), flush=True)
        # A server that takes 10 µs longer for each request: the tracer has to find this time between the read and the response.
        for arm in ("slow-none", "slow-all")[::1 if repetition % 2 else -1]:
            row = take(arm, "50s", repetition, options("control", True, offered_share=50, rate=int(capacity * 0.5), server_options=[apart.CONTROLS[arm]]), binaries, output, env, True)
            failed += row["status"] != "passed"
            print(json.dumps(dict(kind="control", **row)), flush=True)
    print(json.dumps(dict(kind="end", failed=failed)), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

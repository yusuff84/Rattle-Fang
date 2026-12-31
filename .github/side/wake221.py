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
# One request and one step of the tracer: see wake.h.
RECORD, STEP = struct.Struct("<9Q4I5B3x"), struct.Struct("<QIIBBB5x")
FIELDS = ("sent", "left", "arrived", "waking", "running", "read", "answered", "returned", "received", "port", "woken", "reader", "writer", "wakes", "from_idle",
          "client_cpu", "server_cpu", "answer_cpu")
SENT, LEFT, ARRIVED, WAKING, RUNNING, READ, ANSWERED, RETURNED, RECEIVED, PORT, WOKEN, READER, WRITER, WAKES, FROM_IDLE, CLIENT_CPU, SERVER_CPU, ANSWER_CPU = range(18)
RUNS, WOKEN_BY_CLIENT, WOKEN_BY_SERVER, WOKEN_BY_OTHERS = range(4)
IDLE, OTHERS = 0, 1  # In place of a thread id.
# What the CPUs of the server do while a request waits for its read:
#   coming   one is free, and a woken or interrupted server thread starts within 50 µs of its wake
#   late     one is free, and such a thread takes at least 50 µs
#   nobody   one is free, and no server thread is on its way
#   stopped  none is free, and one runs another program or shows no step of the server thread on it for at least 50 µs
#   busy     none is free, and both make progress with server threads
WAITS, STOP_NS = ("coming", "late", "nobody", "stopped", "busy"), 50_000
# The parts of a request on the wire, in order. Their sum is the time from the send of the client to the end of its check.
STAGES = ("send", "claim", "serve", "return", "read", "check")
FEATURES = Path("/sys/kernel/debug/sched/features")
TIMES = ("blocked_ns", "late_ns", "dial_ns", "wire_ns", "receive_ns", "rest_ns")
tracer = None  # The path of the tracer while a sample is traced.
plain_phase = run.request_phase


def traced_phase(client, port, workload, clients, per_client, batch, logs, phase, *rest, **named):
    if phase != "measurement" or tracer is None:
        return plain_phase(client, port, workload, clients, per_client, batch, logs, phase, *rest, **named)
    server, cpus = rest[1], sum(1 << cpu for cpu in rest[2]["cpus"]["server"])
    process = subprocess.Popen(["sudo", str(tracer), f"{tracer}.bpf.o", str(port), str(server), str(cpus), str(logs / "requests.bin"), str(logs / "steps.bin")],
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
    """Give each request of the client its record. A connection is a port and a run of up to 64 requests. Its port is the one whose sends and reads
    come closest to those that the client reports, over the first 16 requests of the run. Each request then takes the record of this port at its own time,
    so a lost record shifts nothing. No record serves two requests."""
    count = len(raw["latency_ns"])
    per_client = count // CLIENTS
    late, blocked, dial = raw["late_ns"], raw["blocked_ns"], raw["dial_ns"]
    records.sort()
    starts, lines = [record[SENT] for record in records], {}
    for record in records:
        lines.setdefault(record[PORT], []).append(record)
    times = {port: [record[SENT] for record in line] for port, line in lines.items()}
    found, gaps, unknown, used = [None] * count, [], 0, set()

    def distance(port, probes):
        line, sends, apart = lines[port], times[port], []
        for sent, end in probes:
            place = bisect.bisect_left(sends, sent - 1000)
            apart.append(abs(sends[place] - sent) + abs(end - line[place][RECEIVED]) if place < len(sends) else 10**12)
        return statistics.median(apart)

    for client in range(CLIENTS):
        due = [begin + (number * CLIENTS + client) * SECOND // rate for number in range(per_client)]
        own = range(client * per_client, (client + 1) * per_client)
        expected = [at + blocked[index] + late[index] + dial[index] for at, index in zip(due, own)]
        ends = [at + raw["latency_ns"][index] for at, index in zip(due, own)]
        firsts = [number for number in range(per_client) if not number or dial[client * per_client + number]] + [per_client]
        for first, end in zip(firsts, firsts[1:]):
            best, probes = None, list(zip(expected[first:end], ends[first:end]))[:16]
            for reach in (20_000, 1_000_000):
                ports = {}
                for sent, _ in probes[:3]:
                    for index in range(bisect.bisect_left(starts, sent - 1000), bisect.bisect_right(starts, sent + reach)):
                        ports[records[index][PORT]] = True
                best = min(((distance(port, probes), port) for port in ports), default=None)
                if best is not None and best[0] < 10_000:
                    break
            if best is None or best[0] > 50_000:
                unknown += 1
                continue
            line, sends = lines[best[1]], times[best[1]]
            for number in range(first, end):
                place = bisect.bisect_left(sends, expected[number] - 1000)
                # The next request of this connection waits for the response to this one.
                limit = min(expected[number] + 1_000_000, expected[number + 1] - 1000 if number + 1 < end else expected[number] + 1_000_000)
                if place < len(sends) and sends[place] <= limit and (best[1], place) not in used:
                    used.add((best[1], place))
                    found[client * per_client + number] = line[place]
                    gaps.append(sends[place] - expected[number])
    return found, gaps, unknown


def at(ordered, permille):
    return round(ordered[(len(ordered) * permille + 999) // 1000 - 1] / 1000, 3) if ordered else None


def spread(values):
    ordered = sorted(values)
    return {"p50": at(ordered, 500), "p90": at(ordered, 900), "p99": at(ordered, 990), "p99.9": at(ordered, 999), "mean": round(statistics.fmean(ordered) / 1000, 3)} if ordered else {}


class Timeline:
    """How long the CPUs of the server were in each of the states of WAITS, for any interval."""

    def __init__(self, steps, records, cpus):
        steps = sorted(steps)
        progress = {cpu: [] for cpu in cpus}
        for time, _, _, cpu, kind, _ in steps:
            if cpu in progress and kind in (RUNS, WOKEN_BY_SERVER):
                progress[cpu].append(time)
        for record in records:
            for time, cpu in ((record[READ], record[SERVER_CPU]), (record[ANSWERED], record[ANSWER_CPU])):
                if time and cpu in progress:
                    progress[cpu].append(time)
        # A change is a time, then what changes by how much: free CPUs, CPUs that are stopped or run others, threads that wait for a CPU, and those
        # that wait long.
        changes, now, ready = [], {}, {}
        for cpu in cpus:
            before = next((step[2] for step in steps if step[3] == cpu and step[4] == RUNS), OTHERS)
            now[cpu] = before
            changes.append((0, int(before == IDLE), int(before == OTHERS), 0, 0))
        spans = {cpu: [] for cpu in cpus}  # When a server thread is on this CPU.
        since = {cpu: 0 for cpu in cpus}

        self.long = {}  # The long waits for a CPU: how many, and how long in all, by the reason why the thread was ready.

        def wait(start, end, why):
            long = end - start >= STOP_NS
            if long and end < 1 << 63:
                count, whole = self.long.get(why, (0, 0))
                self.long[why] = count + 1, whole + end - start
            changes.extend(((start, 0, 0, not long, long), (end, 0, 0, -(not long), -long)))

        for time, thread, before, cpu, kind, still in steps:
            if kind != RUNS:
                if thread not in ready and thread not in now.values():
                    ready[thread] = time, ("client", "server", "others")[kind - WOKEN_BY_CLIENT]
                continue
            old = now[cpu]
            if old > OTHERS:
                spans[cpu].append((since[cpu], time))
            now[cpu], since[cpu] = thread, time
            if thread in ready:
                start, why = ready.pop(thread)
                wait(start, time, why)
            if before > OTHERS and still and before not in ready:
                ready[before] = time, "interrupted"
            changes.append((time, (thread == IDLE) - (old == IDLE), (thread == OTHERS) - (old == OTHERS), 0, 0))
        for start, why in ready.values():
            wait(start, 1 << 63, why)
        self.stops = []
        for cpu in cpus:
            if now[cpu] > OTHERS:
                spans[cpu].append((since[cpu], 1 << 63))
            times, at = sorted(progress[cpu]), 0
            for start, end in zip(times, times[1:]):
                if end - start < STOP_NS:
                    continue
                while at < len(spans[cpu]) and spans[cpu][at][1] < end:
                    at += 1
                if at < len(spans[cpu]) and spans[cpu][at][0] <= start:
                    self.stops.append((start, end))
                    changes += [(start, 0, 1, 0, 0), (end, 0, -1, 0, 0)]
        changes.sort()
        self.times, self.state, self.sums, sums = [], [], [], [0] * len(WAITS)
        free = stopped = coming = late = last = state = 0
        for time, one, two, three, four in changes:
            sums[state] += time - last
            free, stopped, coming, late, last = free + one, stopped + two, coming + three, late + four, time
            state = (0 if coming else 1 if late else 2) if free else 3 if stopped else 4
            self.times.append(time)
            self.state.append(state)
            self.sums.append(tuple(sums))

    def at(self, time):
        return WAITS[self.state[bisect.bisect_right(self.times, time) - 1]]

    def until(self, time):
        place = bisect.bisect_right(self.times, time) - 1
        sums = list(self.sums[place])
        sums[self.state[place]] += time - self.times[place]
        return sums

    def between(self, start, end):
        return [b - a for a, b in zip(self.until(start), self.until(end))]


def analyze(raw, counters, records, steps, rate, cpus):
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
        rows.append(dict(index=index, first=bool(raw["dial_ns"][index]), last=number + 1 < per_client and bool(raw["dial_ns"][index + 1]), record=record, stages=stages, server=record[RETURNED] - record[SENT],
                         whole=raw["latency_ns"][index], before=raw["blocked_ns"][index] + raw["late_ns"][index] + raw["dial_ns"][index],
                         loop=client % loops, wire=raw["wire_ns"][index], late=raw["late_ns"][index]))
    result = dict(requests=count, matched=len(rows), unknown_connections=unknown, counters={k: v for k, v in counters.items() if k != "begin_ns"},
                  negative=sum(min(row["stages"]) < 0 for row in rows), used=len({(row["record"][SENT], row["record"][PORT]) for row in rows}),
                  gap=spread(gaps), least_gap=min(gaps) / 1000,
                  # The client takes this time from the timestamps of the kernel, without the tracer.
                  wire_minus_trace=spread([row["wire"] - row["server"] for row in rows]))
    kept = [row for row in rows if not row["first"]]
    groups = {"kept": kept, "first": [row for row in rows if row["first"]], "last": [row for row in kept if row["last"]],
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
                                       last_share=round(sum(row["last"] for row in slow) / len(slow), 4),
                                       # The mean over all of these requests, so requests without a wake count as zero.
                                       delay=round(sum(delays) / len(slow) / 1000, 3),
                                       longest={stage: round(sum(max(range(6), key=row["stages"].__getitem__) == i for row in slow) / len(slow), 4) for i, stage in enumerate(STAGES)})
    timeline = Timeline(steps, records, cpus)
    first, last = min(record[SENT] for record in records), max(record[RECEIVED] for record in records)
    result["steps"] = len(steps)
    result["whole_run"] = {name: round(value / (last - first), 4) for name, value in zip(WAITS, timeline.between(first, last))}
    result["stops"] = dict(count=len(timeline.stops), share=round(sum(end - start for start, end in timeline.stops) / (last - first) / len(cpus), 5),
                           longest_us=max((end - start for start, end in timeline.stops), default=0) / 1000)
    result["long_waits"] = {why: dict(count=count, share=round(whole / (last - first), 4)) for why, (count, whole) in timeline.long.items()}
    # In which state the requests arrive, how often the arrival wakes a thread, and how long they then wait for their read.
    arrivals = {state: [0, 0, 0] for state in WAITS}
    for row in kept:
        part = arrivals[timeline.at(row["record"][ARRIVED])]
        part[0], part[1], part[2] = part[0] + 1, part[1] + bool(row["record"][WAKING]), part[2] + row["stages"][1]
    result["arrivals"] = {state: dict(count=count, wakes=wakes, claim=round(whole / count / 1000, 3) if count else None) for state, (count, wakes, whole) in arrivals.items()}
    edge = sorted(row["server"] for row in kept)[(len(kept) * 990 + 999) // 1000 - 1]
    result["waits"] = {}
    for name, part in (("all", kept), ("slowest", [row for row in kept if row["server"] >= edge])):
        sums = [0] * len(WAITS)
        for row in part:
            sums = [a + b for a, b in zip(sums, timeline.between(row["record"][ARRIVED], row["record"][READ]))]
        result["waits"][name] = {state: round(value / len(part) / 1000, 3) for state, value in zip(WAITS, sums)}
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
    with gzip.open(folder / f"{name}.steps.gz", "wb", 6) as file:
        file.write((logs / "steps.bin").read_bytes())
    with gzip.open(folder / f"{name}.requests.gz", "wb", 6) as file:
        file.write(json.dumps(dict(columns=FIELDS, count=len(columns[0]), first="int64", others="int32, times as differences to sent, -1 if there is none")).encode() + b"\n")
        file.write(array.array("q", columns[0]).tobytes())
        for number, column in enumerate(columns[1:], 1):
            values = [time - sent if time else -1 for time, sent in zip(column, columns[0])] if number < PORT else column
            file.write(array.array("i", [min(value, 2**31 - 1) for value in values]).tobytes())
    for part in ("measurement.json", "tracer.json"):
        with gzip.open(folder / f"{name}.{part}.gz", "wb", 6) as file:
            file.write((logs / part).read_bytes())


def store_times(raw, folder, name):
    """Keep the times of every request, client after client. A column holds one signed 64-bit number for each request: first the lowest byte of all numbers, then
    the next byte of all, and so on, because this compresses well. The sum of the columns is `latency_ns`, the time from the due time to
    the end of the check. The last column is what the others leave of it."""
    folder.mkdir(parents=True, exist_ok=True)
    with gzip.open(folder / f"{name}.times.gz", "wb", 6) as file:
        file.write(json.dumps(dict(columns=TIMES, count=len(raw["wire_ns"]), clients=CLIENTS, type="int64, byte planes from the lowest")).encode() + b"\n")
        for name in TIMES:
            values = raw[name] if name != "rest_ns" else [whole - sum(parts) for whole, *parts in zip(raw["latency_ns"], *(raw[part] for part in TIMES[:-1]))]
            data = array.array("q", values).tobytes()
            for place in range(8):
                file.write(data[place::8])


def read_times(path):
    with gzip.open(path) as file:
        head = json.loads(file.readline())
        found = {}
        for name in head["columns"]:
            planes = file.read(8 * head["count"])
            data = bytearray(len(planes))
            for place in range(8):
                data[place::8] = planes[place * head["count"]:(place + 1) * head["count"]]
            found[name] = array.array("q", bytes(data)).tolist()
    return found


def take(arm, cell, repetition, diagnostic, binaries, output, env, traced, keep=None, times=None):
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
            "server_cpu_us_per_request", "client_cpu_us_per_request", "server_switches_per_request", "server_peak_rss_mib") if resources[name] is not None})
        if "rate" in diagnostic:
            raw, load = json.loads((logs / "measurement.json").read_bytes()), measurement["load"]
            result.update({name: round(value, 3) for name, value in apart.request_times(raw, CLIENTS, diagnostic["rate"]).items()},
                          latency_p95_us=round(1000 * measurement["latency_ms"]["p95"], 3))
            kept = sorted(time for time, dial in zip(raw["wire_ns"], raw["dial_ns"]) if not dial)
            result.update(kept_p50_us=at(kept, 500), kept_p99_us=at(kept, 990), late_p99_us=round(1000 * load["late_p99_ms"], 3),
                          rate_met=load["rate_met"], client_limits=load["client_limits"], client_cpu_share=round(load["client_cpu_share"], 4))
            if times:
                store_times(raw, output.parent / "raw" / "times", times)
            if traced:
                result["trace"] = analyze(raw, json.loads((logs / "tracer.json").read_text()), list(RECORD.iter_unpack((logs / "requests.bin").read_bytes())),
                                          list(STEP.iter_unpack((logs / "steps.bin").read_bytes())), diagnostic["rate"], diagnostic["cpus"]["server"])
                if keep:
                    store(logs, output.parent / "raw", keep)
    shutil.rmtree(logs, ignore_errors=True)
    if logs.exists():  # The tracer runs as root, so its file belongs to root.
        subprocess.run(["sudo", "rm", "-r", str(logs)], check=True)
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


def set_search(always):
    """Linux looks for a free CPU for a woken thread only while the CPUs that share a cache are not too busy (SIS_UTIL). Without this limit it always looks."""
    subprocess.run(["sudo", "sh", "-c", f"echo {'NO_' if always else ''}SIS_UTIL > {FEATURES}"], check=True)
    now = subprocess.run(["sudo", "cat", str(FEATURES)], capture_output=True, text=True, check=True).stdout.split()
    if ("NO_SIS_UTIL" in now) != always or ("SIS_UTIL" in now) == always:
        raise RuntimeError("the kernel did not take the setting")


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
    binaries = {name: bin_dir / name for name in (*ARMS, *apart.CONTROLS, "client", "tracer")}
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
    # The one factor that changes: whether Linux always looks for a free CPU for a woken thread.
    treatments = [(arm, always, traced) for arm, always in (*((arm, False) for arm in ARMS), ("fang", True), ("axum", True)) for traced in (False, True)]
    for repetition in range(1, repetitions + 1):
        for number, cell in enumerate(cells):
            share, polls = int(cell[:-1]), cell[-1] == "s"
            for arm, always, traced in balanced(treatments, runner * repetitions + repetition + number):
                set_search(always)
                kind = f"{'traced' if traced else 'plain'}-{'always' if always else 'usual'}-{cell}"
                name = f"{cell}-{repetition}-{arm}{'-always' if always else ''}"
                row = take(arm, cell, repetition, options(kind, polls, offered_share=share, rate=int(capacity * share / 100)),
                           binaries, output, env, traced, keep=name if traced and repetition == 1 and arm != "same" else None, times=None if traced else name)
                failed += row["status"] != "passed"
                print(json.dumps(dict(kind="sample", search="always" if always else "usual", **row)), flush=True)
            set_search(False)
        # The controls of benchmarks/apart.py: a server that takes 10 µs longer for each request, or 200 µs longer for one in 50. The tracer has to
        # find this time between the read and the response.
        for arm in list(apart.CONTROLS)[::1 if repetition % 2 else -1]:
            row = take(arm, "50s", repetition, options("control", True, offered_share=50, rate=int(capacity * 0.5), server_options=[apart.CONTROLS[arm]]), binaries, output, env, True)
            failed += row["status"] != "passed"
            print(json.dumps(dict(kind="control", **row)), flush=True)
    print(json.dumps(dict(kind="end", failed=failed)), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

"""Where does the first request of a connection wait? (#799, from #113 and #130)

`measure` takes the samples of one runner with the harness of benchmarks/run.py. Traced samples also follow every connection through the kernel.
Every request stays in the headline numbers. Requests are only split into groups next to them:
  initial    the first request of the first connection of a client
  reconnect  the first request of a later connection
  reused     all others
"""
import argparse, bisect, ctypes, gzip, json, math, os, random, shutil, statistics, struct, subprocess, sys, time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "benchmarks"))
import run

STEP = struct.Struct("<QIIIHBB")
(CONNECT, QUEUED, ACCEPTED, REGISTERED, SEND, ARRIVED, READ, READ_EMPTY, ANSWER, RETURNED, RECEIVED, SWITCH, WAKING, LISTEN, LISTENING) = range(1, 16)
FROM_SERVER, TO_SERVER, STILL_READY = 1, 2, 4
BATCH = 16
# The parts of one request in order. Their sum is the latency that the client reports.
#   dial      from the start until the connection waits in the queue of the listener
#   send      until the request is in the socket of the server
#   accept    until the server has accepted the connection
#   register  until the connection is in epoll
#   claim     until a server thread has read the request
#   serve     until the server sends
#   return    until the response is in the socket of the client
#   notice    until the client has read it
#   check     until the client has checked it
STAGES = ("dial", "send", "accept", "register", "claim", "serve", "return", "notice", "check")
GROUPS = ("initial", "reconnect", "reused")
# Servers and what is done from outside to the thread that accepts, before the measurement starts:
#   first  it runs before every ordinary thread (SCHED_FIFO), so it never waits for a CPU. This needs privileges.
#   short  it asks for a slice of 0.1 ms, so its turn comes earlier. Its share of the CPU stays the same, and Linux 6.12 or later allows it to everybody.
SERVERS = {"fang": "fang", "fang-copy": "fang", "fang-first": "fang", "fang-short": "fang", "axum": "axum", "axum-first": "axum", "axum-short": "axum",
           "gin": "gin", "keratine": "keratine"}
SHORT_SLICE_NS = 100_000
SCHED_SETATTR, SCHED_GETATTR = 314, 315
trace_with = treatment = None
plain_phase = run.request_phase


def set_slice(thread, slice_ns):
    """Both servers accept on their main thread, whose id is that of the process."""
    libc, attributes = ctypes.CDLL(None, use_errno=True), struct.Struct("<IIQiIQQQ")
    wanted = ctypes.create_string_buffer(attributes.pack(attributes.size, os.SCHED_OTHER, 0, 0, 0, slice_ns, 0, 0))
    if libc.syscall(SCHED_SETATTR, thread, wanted, 0):
        raise OSError(ctypes.get_errno(), "sched_setattr")
    found = ctypes.create_string_buffer(attributes.size)
    if libc.syscall(SCHED_GETATTR, thread, found, attributes.size, 0):
        raise OSError(ctypes.get_errno(), "sched_getattr")
    if attributes.unpack(found.raw)[5] != slice_ns:
        raise RuntimeError(f"the kernel did not take the slice: {attributes.unpack(found.raw)}")


def request_phase(client, port, workload, clients, per_client, batch, logs, phase, *rest, **named):
    if phase != "measurement":
        return plain_phase(client, port, workload, clients, per_client, batch, logs, phase, *rest, **named)
    server = rest[1]
    if treatment == "short":
        set_slice(server, SHORT_SLICE_NS)
    if treatment == "first":
        # Both servers accept on their main thread, whose id is that of the process. All other threads exist already and keep their class.
        subprocess.run(["sudo", "chrt", "--fifo", "--pid", "1", str(server)], check=True)
        policies = [os.sched_getscheduler(int(task.name)) for task in Path(f"/proc/{server}/task").iterdir()]
        if sorted(policies)[-2:] != [os.SCHED_OTHER, os.SCHED_FIFO] or os.sched_getscheduler(server) != os.SCHED_FIFO:
            raise RuntimeError(f"unexpected scheduling classes: {policies}")
    if trace_with is None:
        return plain_phase(client, port, workload, clients, per_client, batch, logs, phase, *rest, **named)
    process = subprocess.Popen(["sudo", str(trace_with), f"{trace_with}.bpf.o", str(port), str(server), str(logs / "steps.bin")],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    if process.stdout.readline() != "ready\n":
        raise RuntimeError(f"the tracer did not start: {process.wait()}")
    try:
        return plain_phase(client, port, workload, clients, per_client, batch, logs, phase, *rest, **named)
    finally:
        process.stdin.close()
        counters = process.stdout.read()
        if process.wait(timeout=60):
            raise RuntimeError("the tracer failed")
        (logs / "tracer.json").write_text(counters)


def percentile(ordered, permille):
    return ordered[(len(ordered) * permille + 999) // 1000 - 1] if ordered else None


def group_of(number, batch):
    return "reused" if number % batch else "reconnect" if number else "initial"


def split(latencies, clients, batch):
    """The client writes the latencies of one client after the other."""
    per_client, found = len(latencies) // clients, {name: [] for name in GROUPS}
    for index, value in enumerate(latencies):
        found[group_of(index % per_client, batch)].append(value)
    return found


class Threads:
    """When each thread runs, and when it waits for a CPU."""

    def __init__(self, steps):
        self.runs, self.waits, on, ready = defaultdict(list), defaultdict(list), {}, {}
        self.server = set()
        for at, _, a, b, port, cpu, kind in steps:
            if kind == WAKING:
                self.server.add(a)
                if a not in on:
                    ready.setdefault(a, at)
            elif kind == SWITCH:
                if port & FROM_SERVER: self.server.add(a)
                if port & TO_SERVER: self.server.add(b)
                if a:
                    self.runs[a].append((on.pop(a, 0), at))
                    if port & STILL_READY: ready[a] = at
                if b:
                    on[b] = at
                    if b in ready: self.waits[b].append((ready.pop(b), at))
        end = steps[-1][0]
        for thread, at in on.items(): self.runs[thread].append((at, end))
        for thread, at in ready.items(): self.waits[thread].append((at, end))

    @staticmethod
    def within(spans, start, end):
        place = max(0, bisect.bisect_left(spans, (start,)) - 1)
        total = 0
        while place < len(spans) and spans[place][0] < end:
            total += max(0, min(end, spans[place][1]) - max(start, spans[place][0]))
            place += 1
        return total

    def of(self, thread, start, end):
        """ns that the thread ran, waited for a CPU, and slept."""
        ran, waited = self.within(self.runs[thread], start, end), self.within(self.waits[thread], start, end)
        return ran, waited, max(0, end - start - ran - waited)


def connections(steps):
    """The steps of each connection by its port. A port starts again with the next connect."""
    found, by_thread = defaultdict(list), {}
    for step in steps:
        at, thread, a, _, port, _, kind = step
        if kind == CONNECT:
            found[port].append({"start": at - a, "steps": []})
        elif kind == ACCEPTED:
            by_thread[thread] = port, at
        elif kind == REGISTERED and thread in by_thread:
            port, _ = by_thread.pop(thread)
        elif kind in (SWITCH, WAKING, LISTEN, LISTENING, REGISTERED):
            continue
        found[port].append((at, thread, kind))
    result = {}
    for port, entries in found.items():
        starts = sorted((entry["start"] for entry in entries if isinstance(entry, dict)))
        parts = [dict(start=start, steps=[]) for start in starts]
        for entry in entries:
            if not isinstance(entry, dict):
                place = bisect.bisect_right(starts, entry[0]) - 1
                if place >= 0: parts[place]["steps"].append(entry)
        result[port] = parts
    return result


def follow(raw, steps, batch):
    """One row for each request of the client: its group, its latency and its stages."""
    begin, ports, rows, missing = raw["begin_ns"], connections(steps), [], 0
    for client, worker in enumerate(raw["workers"]):
        own = None
        for number, request in enumerate(worker["requests"]):
            start, end = begin + request["start_ns"], begin + request["validated_ns"]
            if "port" in request:
                own = next((part for part in ports.get(request["port"], ()) if start <= part["start"] <= end), None)
            row = dict(client=client, number=number, group=group_of(number, batch), start=start, end=end)
            rows.append(row)
            if own is None:
                missing += 1
                continue
            times, first = {}, {}
            for at, thread, kind in own["steps"]:
                if start <= at <= end and kind not in times:
                    times[kind], first[kind] = at, thread
            wanted = (SEND, ARRIVED, READ, ANSWER, RETURNED, RECEIVED) + ((QUEUED, ACCEPTED, REGISTERED) if row["group"] != "reused" else ())
            if any(kind not in times for kind in wanted):
                missing += 1
                continue
            points = [start, times.get(QUEUED, start)]
            for kind in (ARRIVED, ACCEPTED, REGISTERED):
                points.append(min(max(points[-1], times.get(kind, 0)), times[READ]))
            points += [times[READ], times[ANSWER], times[RETURNED], times[RECEIVED], end]
            row.update(stages=[b - a for a, b in zip(points, points[1:])], times=times, acceptor=first.get(ACCEPTED), reader=first[READ],
                       sender=first[SEND], empty=sum(kind == READ_EMPTY and start <= at <= end for at, _, kind in own["steps"]))
    return rows, missing


def us(value):
    return None if value is None else round(value / 1000, 2)


def mean(values):
    return us(statistics.fmean(values)) if values else None


def analyze(raw, steps, counters, batch):
    steps.sort()
    rows, missing = follow(raw, steps, batch)
    whole = [row for row in rows if "stages" in row]
    threads = Threads(steps)
    edge = percentile(sorted(row["end"] - row["start"] for row in rows), 990)
    parts = {name: [row for row in whole if row["group"] == name] for name in GROUPS}
    parts["slowest"] = [row for row in whole if row["end"] - row["start"] >= edge]
    ordered = sorted(parts["initial"], key=lambda row: row["end"] - row["start"])
    parts["initial-fast"], parts["initial-slow"] = ordered[:len(ordered) // 4], ordered[-(len(ordered) // 4):]
    result = dict(lost=counters["lost"], missing=missing, negative=sum(min(row["stages"]) < 0 for row in whole), requests=len(rows), stages={})
    for name, part in parts.items():
        if not part: continue
        result["stages"][name] = dict(count=len(part), latency=mean([row["end"] - row["start"] for row in part]),
                                      **{stage: mean([row["stages"][i] for row in part]) for i, stage in enumerate(STAGES)},
                                      empty_reads=round(statistics.fmean(row["empty"] for row in part), 3))
        # What the accepting thread does while a connection waits for it, and what the client thread does while a response waits.
        accepts = [threads.of(row["acceptor"], row["times"][QUEUED], row["times"][ACCEPTED]) for row in part if row["acceptor"]]
        if accepts:
            result["stages"][name]["acceptor"] = dict(zip(("ran", "waited", "slept"), map(mean, zip(*accepts))))
        notices = [threads.of(row["sender"], row["times"][RETURNED], row["times"][RECEIVED]) for row in part]
        result["stages"][name]["client"] = dict(zip(("ran", "waited", "slept"), map(mean, zip(*notices))))
    # The start of the run: from the first connect until the last of the initial connections is accepted.
    first = parts["initial"]
    if first:
        start, end = min(row["start"] for row in first), max(row["times"][ACCEPTED] for row in first)
        done = max(row["end"] for row in first)
        ran, waited, slept = threads.of(first[0]["acceptor"], start, end)
        cpu = {"server": 0, "client": 0}
        clients = {row["sender"] for row in whole}
        for thread in threads.runs:
            side = "server" if thread in threads.server else "client" if thread in clients else None
            if side: cpu[side] += threads.within(threads.runs[thread], start, end)
        result["burst"] = dict(accept_us=us(end - start), done_us=us(done - start), acceptor_ran=us(ran), acceptor_waited=us(waited), acceptor_slept=us(slept),
                               acceptor_waits=[us(b - a) for a, b in threads.waits[first[0]["acceptor"]] if a < end and b > start],
                               answered_before=sum(row["end"] <= end for row in whole), reused_before=sum(row["end"] <= end for row in parts["reused"]),
                               server_cpu=us(cpu["server"]), client_cpu=us(cpu["client"]), cpus=os.cpu_count())
    result["initial"] = [dict(at=us(row["start"] - raw["begin_ns"]), latency=us(row["end"] - row["start"]), stages=list(map(us, row["stages"])))
                         for row in sorted(first, key=lambda row: row["times"][ACCEPTED])]
    return result


def take(arm, cell, repetition, traced, binaries, output, env, keep):
    global trace_with, treatment
    workload, mode, clients, requests, stagger = cell
    fresh = output / "server"  # A file that stays keeps the same memory pages for the whole job, and so favors one server.
    shutil.copyfile(binaries[SERVERS[arm]], fresh)
    fresh.chmod(0o755)
    trace_with, treatment = binaries["tracer"] if traced else None, arm.partition("-")[2]
    variant = f"{'traced' if traced else 'plain'}-{requests}-{stagger}"
    started = time.monotonic()
    row = run.sample(arm, workload, clients, mode, repetition, {"client": binaries["client"], arm: fresh}, output, env,
                     dict(variant=variant, requests=requests, stagger_ms=stagger, trace=traced))
    trace_with = treatment = None
    fresh.unlink()
    logs, batch = output / row["logs"], row["max_requests_per_connection"]
    result = dict(server=arm, workload=workload, mode=mode, clients=clients, requests=requests, stagger_ms=stagger, repetition=repetition, traced=traced,
                  status=row["status"], reason=row["reason"])
    if row["status"] == "passed":
        raw = json.loads((logs / "measurement.json").read_bytes())
        result.update({name: value for name, value in run.latency_metrics(row).items()})
        measurement = row["measurement"]
        result["p999_ms"] = percentile(sorted(raw["latency_ns"]), 999) / 1e6
        result["max_ms"] = measurement["max_latency_ms"]
        result["elapsed_ms"] = raw["elapsed_ns"] / 1e6
        before, after = (measurement["tcp"][side] for side in ("before", "after"))
        result["tcp"] = [before, after]
        parts = split(raw["latency_ns"], clients, batch)
        edge = percentile(sorted(raw["latency_ns"]), 990)
        for name, values in parts.items():
            values.sort()
            result[name] = {"count": len(values), "slowest": sum(value >= edge for value in values),
                            **{f"p{p / 10:g}_ms": value / 1e6 if (value := percentile(values, p)) is not None else None for p in (500, 990)}}
        if traced:
            steps = list(STEP.iter_unpack((logs / "steps.bin").read_bytes()))
            result["trace"] = analyze(raw, steps, json.loads((logs / "tracer.json").read_text()), batch)
        if keep:
            folder = output.parent / "raw"
            folder.mkdir(exist_ok=True)
            for name in ("measurement.json", "steps.bin") if traced else ("measurement.json",):
                with gzip.open(folder / f"{logs.name}.{name}.gz", "wb", 6) as file:
                    file.write((logs / name).read_bytes())
    subprocess.run(["sudo", "rm", "-r", str(logs)], check=True)  # The tracer runs as root, and so do its files.
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


PLANS = {
    # arms, cells (workload, mode, clients, requests, stagger in ms), with and without the tracer
    "pilot": [
        (("fang", "fang-first", "fang-short", "axum", "axum-first", "axum-short"), [("plaintext", "keep-alive", 64, 4096, 0)], (False, True)),
        (("fang", "axum"), [("plaintext", "keep-alive", 64, 4096, 50)], (False,)),
    ],
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("plan", choices=PLANS)
    parser.add_argument("binaries", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("repetitions", type=int)
    parser.add_argument("runner", type=int)
    args = parser.parse_args()
    output = args.output.resolve() / "samples"
    output.mkdir(parents=True)
    run.request_phase = request_phase
    names = {SERVERS[arm] for arms, _, _ in PLANS[args.plan] for arm in arms}
    binaries = {name: args.binaries.resolve() / name for name in (*sorted(names), "client", "tracer")}
    print(json.dumps(dict(kind="binaries", **{name: value["sha256"] for name, value in run.binary_identity(binaries).items()})), flush=True)
    cases = [(arm, cell, traced) for arms, cells, modes in PLANS[args.plan] for cell in cells for arm in arms for traced in modes]
    failed = 0
    for repetition in range(1, args.repetitions + 1):
        # A random order for each repetition, the same again for the same runner number.
        random.Random(f"{args.runner}-{repetition}").shuffle(order := list(cases))
        for arm, cell, traced in order:
            row = take(arm, cell, repetition, traced, binaries, output, dict(os.environ), keep=repetition <= 2 or cell[2:] == (64, 4096, 0) and not traced)
            failed += row["status"] != "passed"
            print(json.dumps(dict(kind="sample", **row)), flush=True)
    print(json.dumps(dict(kind="end", failed=failed)), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

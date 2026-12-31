"""Attribute the latency of a burst after a quiet period to its stages, and compare worker pools on one host (#815).

measure.py run PLAN BIN_DIRECTORY OUTPUT    measure every row of the plan, and keep the raw times
measure.py report OUTPUT...                 repeat the analysis from the kept times

A plan is a JSON object: {"cells": [{"placement", "wait_ms", "clients", "per_client"}], "arms": {name: [binary, mode]}, "blocks": n}.
Each block runs every arm once in every cell, in an order that rotates and reverses, so no arm keeps a place."""
import array, gzip, json, os, re, statistics, subprocess, sys, time
from pathlib import Path

QUIET_SECONDS, WARMUP = 3.0, 4
FIELDS = ("begin", "dial", "queue", "handler", "return")  # Microseconds since the start of the phase, then the parts of the latency in nanoseconds.
COUNTERS = ("ListenOverflows", "ListenDrops", "TCPTimeouts", "TCPSynRetrans", "TCPLossProbes", "RetransSegs")
# A listener that dropped a connection or a retransmission timeout adds at least 200 ms that no server policy explains.
# A loss probe repeats a segment that has arrived: the server acknowledges a request with its response, after the wait.
REFUSED = ("ListenOverflows", "ListenDrops", "TCPTimeouts", "TCPSynRetrans")


def counters():
    found = {}
    for name in ("netstat", "snmp"):
        lines = Path(f"/proc/self/net/{name}").read_text().splitlines()
        for keys, values in zip(lines[::2], lines[1::2]):
            found.update((key, int(value)) for key, value in zip(keys.split()[1:], values.split()[1:]) if key in COUNTERS)
    return found


def clock_start(line):
    """The raw monotonic time in the debug form of a Rattle Instant."""
    seconds, nanos = re.search(r"tv_sec: (\d+), tv_nsec: (\d+)", line).groups()
    return int(seconds) * 1_000_000_000 + int(nanos)


def memory(pid):
    found = {}
    for name, keys in (("status", ("VmSize", "VmRSS", "VmHWM", "RssAnon", "RssFile", "VmPTE", "Threads")), ("smaps_rollup", ("Pss", "Private_Dirty", "AnonHugePages"))):
        for line in Path(f"/proc/{pid}/{name}").read_text().splitlines():
            key, _, value = line.partition(":")
            if key in keys:
                found[key] = int(value.split()[0])
    return found


def placement(name):
    if name == "shared":
        cpus = sorted(os.sched_getaffinity(0))
        return cpus, cpus
    cores = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        cores.setdefault(Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text().strip(), []).append(cpu)
    cores, half = list(cores.values()), len(cores) // 2
    if not half:
        raise RuntimeError("a split needs two cores")
    return sum(cores[:half], []), sum(cores[half:], [])


def phase(binaries, server, port, base, cell, per_client, cpus, output):
    clock = (~server.pid << 3) | 2  # The CPU time of the whole server, with the threads that have ended.
    before, start = counters(), time.clock_gettime(clock)
    text = subprocess.run([binaries / "load", str(port), str(base), str(cell["clients"]), str(per_client), output, *map(str, cpus)],
                          check=True, capture_output=True, text=True, timeout=180).stdout
    result = json.loads(text)
    result["server_cpu_us"] = round((time.clock_gettime(clock) - start) * 1e6)
    result["tcp"] = {key: value - before[key] for key, value in counters().items()}
    values = array.array("q")
    values.frombytes(Path(output).read_bytes())
    os.unlink(output)
    if len(values) != 6 * cell["clients"] * per_client:
        raise RuntimeError("samples are missing")
    # start, connected, sent, received, entered, left. The time from the connection to the send belongs to the client.
    columns = [array.array("I", column) for column in (
        ((value - result["start_ns"]) // 1000 for value in values[0::6]), (b - a for a, b in zip(values[0::6], values[2::6])),
        (b - a for a, b in zip(values[2::6], values[4::6])), (b - a for a, b in zip(values[4::6], values[5::6])),
        (b - a for a, b in zip(values[5::6], values[3::6])))]
    return result, columns


def measure(row, binaries, directory):
    cell, (binary, mode) = row["cell"], row["arm_command"]
    server_cpus, client_cpus = placement(cell["placement"])
    row["cpus"] = {"server": server_cpus, "client": client_cpus}
    name = f"{row['block']:02}-{cell['placement']}-{cell['wait_ms']}-{cell['clients']}-{row['arm']}"
    row["name"], errors = name, directory / f"{name}.log"
    with errors.open("wb") as log:
        server = subprocess.Popen(["taskset", "-c", ",".join(map(str, server_cpus)), binaries / binary, mode, str(cell["wait_ms"])],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
        try:
            ready = server.stdout.readline().decode()
            port, base = int(ready.split()[1]), clock_start(ready)
            time.sleep(0.3)
            row["memory"] = {"ready": memory(server.pid)}
            scratch = str(directory / "scratch.bin")
            row["warmup"], _ = phase(binaries, server, port, base, cell, WARMUP, client_cpus, scratch)
            row["burst"], burst = phase(binaries, server, port, base, cell, cell["per_client"], client_cpus, scratch)
            row["memory"]["after"] = memory(server.pid)
            time.sleep(QUIET_SECONDS)
            row["memory"]["quiet"] = memory(server.pid)
            row["reburst"], reburst = phase(binaries, server, port, base, cell, cell["per_client"], client_cpus, scratch)
            row["memory"]["reburst"] = memory(server.pid)
        finally:
            server.stdin.close()
            row["exit"] = server.wait(timeout=30)
    if row["exit"]:
        raise RuntimeError(f"server exit {row['exit']}")
    with gzip.open(directory / f"{name}.times.gz", "wb", 3) as file:
        for column in burst + reburst:
            file.write(column.tobytes())
    return burst, reburst


def percentile(ordered, permille):
    return ordered[(len(ordered) * permille + 999) // 1000 - 1] / 1e6


def stages(columns, chosen):
    """The mean of every part of the latency over the chosen requests, in milliseconds."""
    return {name: round(statistics.fmean(columns[place][index] for index in chosen) / 1e6, 3) for place, name in enumerate(FIELDS) if place}


def describe(result, columns, per_client):
    latency = [sum(parts) for parts in zip(*columns[1:])]
    ordered, count = sorted(latency), len(latency)
    slow = sorted(range(count), key=latency.__getitem__)[-(count // 100):]
    return {"rps": round(count / (result["end_ns"] - result["start_ns"]) * 1e9), **{f"p{p / 10:g}": round(percentile(ordered, p), 3) for p in (500, 950, 990, 999)},
            "max": round(ordered[-1] / 1e6, 3), "server_us": round(result["server_cpu_us"] / count, 2), "client_us": round(result["client_cpu_us"] / count, 2),
            "slow": stages(columns, slow), "slow_first": sum(index % per_client == 0 for index in slow) / len(slow),
            "wave": stages(columns, range(0, count, per_client)), "steady_p99": round(percentile(sorted(latency[i] for i in range(count) if i % per_client), 990), 3)}


def growth(log, result, columns):
    """What the pool did while the slowest requests of the burst waited for a worker. Only the traced build writes these lines."""
    ticks, enters, base = [], [], 0
    for line in log.read_text().splitlines():
        words = line.split()
        if words and words[0] == "BASE":
            base = clock_start(line)
        elif words and words[0] == "TICK":
            values = [int(word) for word in words[1:]]
            for place in (0, 1, 6, 7):
                values[place] += base if values[place] else 0
            ticks.append(values)
        elif words and words[0] == "ENTER":
            enters.append(base + int(words[1]))
    begin, end = result["start_ns"], result["end_ns"]
    ticks = [tick for tick in ticks if begin <= tick[0] <= end]
    grown = [tick for tick in ticks if tick[6]]
    if not grown:
        return None
    steps = []
    for number, tick in enumerate(grown):
        until = grown[number + 1][8] if number + 1 < len(grown) else len(enters)
        started = sorted(value - tick[6] for value in enters[tick[8]:until])
        steps.append({"at_ms": round((tick[0] - begin) / 1e6, 2), "live": tick[2], "watchers": tick[3], "ready": tick[5], "spawned": len(started), "observe_us": (tick[1] - tick[0]) // 1000,
                      "decide_us": (tick[6] - tick[1]) // 1000, "spawn_us": (tick[7] - tick[6]) // 1000, "enter_us": [round(started[(len(started) - 1) * p // 100] / 1000) for p in (50, 99, 100)] if started else None})
    # Label the time line of the pool. Everything else before the last step is a pause between two growth ticks.
    spans = {"before the first decision": [(begin, grown[0][0])], "observe and reserve": [(tick[0], tick[6]) for tick in grown],
             "spawn": [(tick[6], tick[7]) for tick in grown], "between growth steps": [(a[7], b[0]) for a, b in zip(grown, grown[1:])], "after the last step": [(grown[-1][7], 1 << 62)]}
    latency = [sum(parts) for parts in zip(*columns[1:])]
    slow = sorted(range(len(latency)), key=latency.__getitem__)[-(len(latency) // 100):]
    share = {}
    for name, pieces in spans.items():
        total = 0
        for index in slow:
            sent = begin + columns[0][index] * 1000 + columns[1][index]
            entered = sent + columns[2][index]
            total += sum(max(0, min(entered, b) - max(sent, a)) for a, b in pieces)
        share[name] = round(total / len(slow) / 1e6, 3)
    return {"steps": steps, "queue_of_slowest_ms": share}


def load(directory, row):
    data = array.array("I")
    data.frombytes(gzip.decompress((directory / f"{row['name']}.times.gz").read_bytes()))
    count = row["cell"]["clients"] * row["cell"]["per_client"]
    columns = [data[place * count:(place + 1) * count] for place in range(10)]
    return columns[:5], columns[5:]


def analyse(directory, row, burst, reburst):
    per_client = row["cell"]["per_client"]
    row["results"] = {"burst": describe(row["burst"], burst, per_client), "reburst": describe(row["reburst"], reburst, per_client)}
    row["growth"] = {name: growth(directory / f"{row['name']}.log", row[name], columns) for name, columns in (("burst", burst), ("reburst", reburst))}
    row["refused"] = {name: row[name]["tcp"] for name in ("burst", "reburst") if any(row[name]["tcp"][key] for key in REFUSED)}


def summary(rows):
    cells = {}
    for row in rows:
        cells.setdefault(tuple(row["cell"].values()), {}).setdefault(row["arm"], []).append(row)
    for cell, arms in cells.items():
        print(f"\n### {cell[0]} CPUs, wait {cell[1]} ms, {cell[2]} clients, {cell[3]} requests per client\n")
        print("| Arm | Rows | Refused | Burst req/s | P99 | Reburst req/s | P50 | P95 | P99 | P99.9 | steady P99 | Server µs/req | Client µs/req | slowest 1%: dial / queue / handler / return | RSS MiB ready / after / quiet / peak | Threads quiet |")
        print("| --- |" + " ---: |" * 15)
        for arm, group in arms.items():
            good = [row for row in group if not row["refused"]]
            if not good:
                print(f"| {arm} | {len(group)} | {len(group)} |")
                continue
            middle = lambda read: statistics.median(read(row) for row in good)
            value = lambda name, key: f"{middle(lambda row: row['results'][name][key]):.2f}"
            spread = [row["results"]["reburst"]["p99"] for row in good]
            print(f"| {arm} | {len(group)} | {len(group) - len(good)} | {value('burst', 'rps')} | {value('burst', 'p99')} | {value('reburst', 'rps')} | {value('reburst', 'p50')} | {value('reburst', 'p95')} | "
                  f"{value('reburst', 'p99')} ({min(spread):.1f}–{max(spread):.1f}) | {value('reburst', 'p99.9')} | {value('reburst', 'steady_p99')} | {value('reburst', 'server_us')} | {value('reburst', 'client_us')} | "
                  + " / ".join(f"{middle(lambda row: row['results']['reburst']['slow'][key]):.1f}" for key in FIELDS[1:]) + " | "
                  + " / ".join(f"{middle(lambda row: row['memory'][at][key]) / 1024:.2f}" for at, key in (("ready", "VmRSS"), ("after", "VmRSS"), ("quiet", "VmRSS"), ("reburst", "VmHWM")))
                  + f" | {middle(lambda row: row['memory']['quiet']['Threads']):.0f} |")
        for arm, group in arms.items():
            traced = [row["growth"]["reburst"] for row in group if row["growth"]["reburst"]]
            if traced:
                print(f"\n{arm}, where the slowest 1% of the reburst queued (median ms): " + ", ".join(
                    f"{name} {statistics.median(row['queue_of_slowest_ms'][name] for row in traced):.2f}" for name in traced[0]["queue_of_slowest_ms"]))
                print("\nSteps of the first row: `" + json.dumps(traced[0]["steps"]) + "`")


def main():
    if sys.argv[1] == "report":
        rows = []
        for directory in map(Path, sys.argv[2:]):
            for line in (directory / "rows.jsonl").read_text().splitlines():
                row = json.loads(line)
                analyse(directory, row, *load(directory, row))
                rows.append(row)
        return summary(rows)
    plan, binaries, directory = json.loads(Path(sys.argv[2]).read_text()), Path(sys.argv[3]).resolve(), Path(sys.argv[4]).resolve()
    directory.mkdir(parents=True)
    arms, rows = list(plan["arms"].items()), []
    with (directory / "rows.jsonl").open("w") as file:
        for block in range(plan["blocks"]):
            for place, cell in enumerate(plan["cells"]):
                turn = (block + place) % len(arms)
                order = arms[turn:] + arms[:turn]
                for arm, command in order[::-1] if block % 2 else order:
                    row = {"block": block, "cell": cell, "arm": arm, "arm_command": command}
                    times = measure(row, binaries, directory)
                    analyse(directory, row, *times)
                    file.write(json.dumps(row) + "\n")
                    file.flush()
                    rows.append(row)
                    print(row["name"], row["results"]["reburst"]["rps"], row["results"]["reburst"]["p99"], row["refused"] or "", file=sys.stderr, flush=True)
    summary(rows)


main()

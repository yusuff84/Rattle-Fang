"""One request per connection on one server CPU, no fixed rate, from the client in C: what does the CPU do while the slowest requests wait?
Arguments: folder of the binaries, repetitions, runner, servers separated by commas."""
import bisect, json, math, os, re, subprocess, sys, tempfile, time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import gap_common as g

BINARIES, REPETITIONS, RUNNER, SERVERS = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), sys.argv[4].split(",")
CELLS = [tuple(map(int, cell.split("x"))) for cell in (sys.argv[5] if len(sys.argv) > 5 else "64x1").split(",")]
SERVER_CPU, CLIENT_CPUS = g.layouts()["one"]


def tracer(port):
    name = tempfile.mktemp(prefix="trace-")
    sink, out = open(name, "w"), open(name)
    process = subprocess.Popen(["taskset", "-c", CLIENT_CPUS.split(",")[-1], "sudo", "env", "BPFTRACE_PERF_RB_PAGES=4096", "bpftrace", str(HERE / "tail.bt"), str(port), SERVER_CPU],
                               stdout=sink, stderr=subprocess.STDOUT)
    deadline = time.time() + 60
    while True:
        out.seek(0)
        if "READY" in out.read(): break
        if process.poll() is not None or time.time() > deadline:
            out.seek(0)
            raise RuntimeError("bpftrace: " + out.read()[-2000:])
        time.sleep(0.05)
    time.sleep(0.5)

    def finish():
        subprocess.run(["sudo", "pkill", "-INT", "-x", "bpftrace"], check=True)
        process.wait(timeout=60)
        out.seek(0)
        os.unlink(name)
        return out.read()
    return finish


def spread(values):
    ordered = sorted(values)
    return [round(ordered[math.ceil(len(ordered) * q) - 1], 1) for q in (0.5, 0.9, 0.99, 0.999)] + [round(sum(ordered) / len(ordered), 1)]


PHASES = ("open to request", "to accept", "to receive", "to answer", "to arrive", "to read")


def analyze(text, pid, main):
    rows, runs, yields, names = [], [], [], {}
    last = None
    for line in text.splitlines():
        part = line.split()
        if not part: continue
        if part[0] == "N" and len(part) == 11: rows.append(list(map(int, part[1:])))
        elif part[0] == "S" and len(part) >= 6:
            stamp, old, blocked, new = map(int, part[1:5])
            if last: runs.append([last[0], stamp, last[1], "b" if blocked else "p"])
            last = (stamp, new)
            names[new] = " ".join(part[5:])
        elif part[0] == "Y" and len(part) == 3: yields.append((int(part[1]), int(part[2])))
    lost = sum(map(int, re.findall(r"Lost (\d+) events", text)))
    rows = [row for row in rows if all(row[:7])]
    if len(rows) < 1000: return dict(connections=len(rows), lost=lost, error=text[-1500:])
    starts = [run[0] for run in runs]
    for stamp, tid in yields:
        at = bisect.bisect_right(starts, stamp) - 1
        if 0 <= at < len(runs) and runs[at][2] == tid and runs[at][1] - stamp < 20_000 and runs[at][3] == "p": runs[at][3] = "y"
    seconds = (runs[-1][1] - runs[0][0]) / 1e9
    tids = {row[k] for row in rows for k in (7, 8, 9)}

    def role(tid, holder):
        if tid == 0: return "idle"
        if tid == holder: return "holder"
        if tid == main: return "main"
        if tid in tids or names.get(tid, "") == names.get(next(iter(tids)), None): return "worker"
        return names.get(tid, "?")

    table = []
    for row in rows:
        opened, arrived, accepted, received, sent, came, read = row[:7]
        table.append([(arrived - opened) / 1e3, (max(accepted, arrived) - arrived) / 1e3, (received - max(accepted, arrived)) / 1e3, (sent - received) / 1e3, (came - sent) / 1e3, (read - came) / 1e3])
    whole = [(row[6] - row[0]) / 1e3 for row in rows]
    inside = [(row[4] - row[1]) / 1e3 for row in rows]
    order = sorted(range(len(rows)), key=whole.__getitem__)
    out = dict(connections=len(rows), lost=lost, latency=spread(whole), inside=spread(inside), phases={name: spread([line[k] for line in table]) for k, name in enumerate(PHASES)})
    kinds = defaultdict(int)
    for run in runs: kinds[("idle" if run[2] == 0 else "main" if run[2] == main else "worker" if run[2] in tids else names.get(run[2], "?")) + " " + run[3]] += 1
    out["switches a second"] = {kind: round(count / seconds) for kind, count in sorted(kinds.items(), key=lambda item: -item[1])[:14]}
    out["yields a second"] = round(len(yields) / seconds)
    # How long a thread that gives the CPU up waits for its next run, and how long one that is preempted.
    begins = defaultdict(list)
    for run in runs: begins[run[2]].append(run[0])
    for end, name in (("y", "off after a yield"), ("p", "off after a preemption")):
        off = []
        for run in runs:
            if run[3] == end and run[2] in tids | {main}:
                at = bisect.bisect_left(begins[run[2]], run[1])
                if at < len(begins[run[2]]): off.append((begins[run[2]][at] - run[1]) / 1e3)
        if len(off) >= 20: out[name] = spread(off)
    sent = sorted(row[4] for row in rows)
    slow = order[-max(len(rows) // 100, 1):]
    shares, waits = defaultdict(float), []
    for index in slow:
        row = rows[index]
        at = max(bisect.bisect_right(starts, row[1]) - 1, 0)
        while at < len(runs) and runs[at][0] < row[4]:
            shares[role(runs[at][2], row[8])] += (min(runs[at][1], row[4]) - max(runs[at][0], row[1])) / 1e3 / len(slow)
            at += 1
        waits.append(bisect.bisect_left(sent, row[4]) - bisect.bisect_right(sent, row[1]))
    out["slowest"] = dict(latency=round(sum(whole[i] for i in slow) / len(slow), 1), phases={name: round(sum(table[i][k] for i in slow) / len(slow), 1) for k, name in enumerate(PHASES)},
                          served_meanwhile=round(sum(waits) / len(waits), 1), cpu={name: round(value, 1) for name, value in sorted(shares.items(), key=lambda item: -item[1])[:10]},
                          accepted_early=round(sum(rows[i][2] < rows[i][1] for i in slow) / len(slow), 3), moved=round(sum(rows[i][7] != rows[i][8] for i in slow) / len(slow), 3))
    out["accepted_early"] = round(sum(row[2] < row[1] for row in rows) / len(rows), 3)
    # The way of one slow request in detail.
    examples = []
    for index in (order[-len(rows) // 200], order[-len(rows) // 150]):
        row, letters, text_ = rows[index], {}, []
        marks = sorted((row[k], name) for k, name in ((0, "OPEN"), (1, "REQUEST"), (2, "ACCEPT"), (3, "RECEIVE"), (4, "ANSWER"), (6, "READ")))
        at = max(bisect.bisect_right(starts, row[0]) - 1, 0)
        while at < len(runs) and runs[at][0] < row[6] and len(text_) < 90:
            begin, end, tid, how = runs[at]
            label = "idle" if tid == 0 else "main" if tid == main else letters.setdefault(tid, "W%d" % (len(letters) + 1)) if tid in tids or names.get(tid) == names.get(next(iter(tids))) else names.get(tid, "?")
            inside_ = [f"{name}@{(stamp - begin) / 1e3:.0f}" for stamp, name in marks if begin <= stamp < end]
            served = bisect.bisect_left(sent, end) - bisect.bisect_left(sent, begin)
            text_.append(f"{label} {(end - begin) / 1e3:.0f}{how}" + (f"/{served}" if served else "") + ("[" + " ".join(inside_) + "]" if inside_ else ""))
            at += 1
        examples.append(f"{whole[index]:.0f} us: " + ", ".join(text_))
    out["examples"] = examples
    return out


def sample(name, clients, batch, total, traced):
    with tempfile.TemporaryFile("w+") as out:
        server = subprocess.Popen(["taskset", "-c", SERVER_CPU, str(BINARIES / name)], stdin=subprocess.PIPE, stdout=out)
        try:
            while True:
                out.seek(0)
                line = out.read()
                if line.endswith("\n"): break
                if server.poll() is not None: raise RuntimeError(f"server ended with {server.returncode}")
                time.sleep(0.02)
            port = line.split()[1]

            def run(requests):
                command = ["taskset", "-c", CLIENT_CPUS, str(BINARIES / "storm"), port, str(clients), str(batch), str(requests), str(len(CLIENT_CPUS.split(","))), "0", "1"]
                return json.loads(subprocess.run(command, check=True, capture_output=True, text=True).stdout)

            run(clients * batch * 2)
            finish = tracer(port) if traced else None
            before = g.switches(server.pid)
            row = run(total)
            row["waits"], row["preempted"] = (round((b - a) / row["requests"], 3) for a, b in zip(before, g.switches(server.pid)))
            if finish: row["trace"] = analyze(finish(), server.pid, server.pid)
            return row
        finally:
            server.stdin.close()
            server.wait(timeout=60)


print("slice", *(Path(p).read_text().strip() for p in ("/proc/sys/kernel/sched_autogroup_enabled",) if Path(p).exists()), subprocess.run("sudo cat /sys/kernel/debug/sched/base_slice_ns /sys/kernel/debug/sched/features; grep -E 'CONFIG_HZ=|CONFIG_PREEMPT' /boot/config-$(uname -r)", shell=True, capture_output=True, text=True).stdout, flush=True)
for repetition in range(REPETITIONS):
    for clients, batch in CELLS:
        names = [(server, traced) for server in SERVERS for traced in (False, True)]
        for server, traced in g.balanced(names, (RUNNER - 1) * REPETITIONS + repetition):
            row = sample(server, clients, batch, 65536 if batch == 1 else 262144, traced)
            print(json.dumps(dict(kind="tail", server=server, clients=clients, batch=batch, traced=traced, repetition=repetition, **row)), flush=True)

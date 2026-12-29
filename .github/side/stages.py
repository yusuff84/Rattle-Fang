"""Few clients at shares of the capacity on separate CPUs: in which stage does a request wait? Arguments: directory with the binaries, repetitions, number of this runner, servers."""
import json, os, re, statistics, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import gap_common as g

# The client sends until the server socket has the bytes, a server thread reads them, it sends the response, the client socket has it, the client reads it.
STAGES = ("send", "claim", "serve", "return", "read")
CLIENTS, BATCH, TOTAL, CALIBRATIONS = 16, 64, 65536, 3  # A client sends at most 4,096 requests.
SHARES = (50, 65)  # Percent of the capacity. The tracer needs some CPU time of its own.


def tracer(script):
    def start(port):
        out = tempfile.TemporaryFile("w+")
        process = subprocess.Popen(["sudo", "env", "BPFTRACE_PERF_RB_PAGES=2048", "bpftrace", str(HERE / script), str(port)],
                                   stdout=out, stderr=subprocess.STDOUT)
        deadline = time.time() + 30
        while True:
            out.seek(0)
            if "READY" in out.read():
                break
            if process.poll() is not None or time.time() > deadline:
                out.seek(0)
                raise RuntimeError("bpftrace: " + out.read()[-2000:])
            time.sleep(0.05)
        out.seek(0, os.SEEK_END)
        time.sleep(0.3)

        def finish():
            subprocess.run(["sudo", "pkill", "-INT", "-x", "bpftrace"], check=True)
            process.wait(timeout=60)
            out.seek(0)
            return out.read()
        return finish
    return start


def path(text, interval_ns):
    found = [[int(word) for word in line.split()[1:]] for line in text.splitlines() if re.fullmatch(r"R [12]( \d+){6}", line)]
    lost = sum(int(count) for count in re.findall(r"Lost (\d+) events", text))
    if not found:
        return {"error": text[-1500:]}
    out = {"lost": lost}
    for group, kind in (("later", 1), ("first", 2)):
        rows = sorted((row[1:6] for row in found if row[0] == kind), key=sum)
        count = len(rows)
        if count < 100:
            continue
        flags = [row[6] for row in found if row[0] == kind]
        part = {"count": count, "server_inside": sum(flag & 1 for flag in flags), "client_inside": sum(flag >> 1 for flag in flags),
                "over_half_interval": sum(sum(row) > interval_ns / 2 for row in rows)}  # A client sends its next request after one interval.
        slow = rows[int(0.99 * count):]
        part["slowest1"] = {stage: round(statistics.fmean(row[i] for row in slow) / 1000, 2) for i, stage in enumerate(STAGES)}
        part["largest"] = {stage: round(sum(max(range(5), key=row.__getitem__) == i for row in slow) / len(slow), 3) for i, stage in enumerate(STAGES)}
        for name, q in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99)):
            part[name] = {stage: round(sorted(row[i] for row in rows)[int(q * count)] / 1000, 2) for i, stage in enumerate(STAGES)}
            part[name]["whole"] = round(sum(rows[int(q * count)]) / 1000, 2)
        out[group] = part
    return out


def queue(text):
    rows = re.findall(r"^@(\w+)\[(.+), (\d)\]: (\d+)$", text, re.M)
    out = {}
    for name, program, kind, value in rows:
        out.setdefault(f"{program}/{'wake' if kind == '1' else 'preempted'}", {})[name] = int(value)
    kept = sorted(out.items(), key=lambda item: -item[1].get("count", 0))[:8]
    return dict(kept) if kept else {"error": text[-1500:]}


def main():
    binaries, repetitions, runner, names = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4:]
    place = g.layouts()["split"]
    modes = {"control": (None, None), "path": (tracer("stages.bt"), path), "queue": (tracer("queue.bt"), lambda text, _: queue(text))}
    # Like the official matrix: closed-loop throughput, then the lower of the two medians.
    closed = {name: [] for name in ("base", "axum")}
    for repetition in range(CALIBRATIONS):
        for name in g.balanced(list(closed), runner + repetition):
            closed[name].append(g.measure(f"{binaries}/client", f"{binaries}/{name}", place, CLIENTS, BATCH, 0, total=TOTAL)["rps"])
    capacity = min(statistics.median(values) for values in closed.values())
    print(json.dumps({"capacity": capacity, "closed": closed}), flush=True)
    for repetition in range(repetitions):
        for cell, share in enumerate(SHARES):
            rate = round(capacity * share / 100)
            for mode, (watch, read) in modes.items():
                if mode == "queue" and repetition >= 4:
                    continue
                for name in g.balanced(names, runner * repetitions + repetition + cell):
                    row = g.measure(f"{binaries}/client", f"{binaries}/{name}", place, CLIENTS, BATCH, rate, total=TOTAL, watch=watch)
                    if read:
                        row["trace"] = read(row["trace"], 1e9 * CLIENTS / rate)
                    print(json.dumps(dict(kind="stages", server=name, place="split-stages", clients=CLIENTS, batch=BATCH, share=share, rate=rate, mode=mode,
                                          repetition=repetition, **row)), flush=True)


if __name__ == "__main__":
    main()

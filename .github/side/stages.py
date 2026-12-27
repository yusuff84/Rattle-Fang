"""One server CPU: where does the first request of a new connection wait? Each server runs with the tracer and without it.
Arguments: folder of the binaries, folder for the raw traces, repetitions, runner."""
import gzip, json, math, os, re, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import gap_common as g

SERVERS = ("base", "due", "single", "pace", "axum")
STAGES = ("accept", "receive", "answer", "whole", "send")


def tracer(cpu, spare):
    def start(port):
        # The tracer writes through its own handle: a shared one would also share the read position.
        name = tempfile.mktemp(prefix="trace-")
        sink, out = open(name, "w"), open(name)
        process = subprocess.Popen(["taskset", "-c", spare, "sudo", "env", "BPFTRACE_PERF_RB_PAGES=4096", "bpftrace", str(HERE / "stages.bt"), str(port), cpu],
                                   stdout=sink, stderr=subprocess.STDOUT)
        deadline = time.time() + 60
        while True:
            out.seek(0)
            if "READY" in out.read():
                break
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
    return start


def spread(values):
    ordered = sorted(values)
    at = [round(ordered[math.ceil(len(ordered) * q) - 1], 1) for q in (0.5, 0.9, 0.99)]
    return at + [round(sum(ordered) / len(ordered), 1)]


def analyze(text):
    """Stages in microseconds: [50th, 90th and 99th percentile, mean]. Nothing is estimated for a connection without all events."""
    events = []
    for line in text.splitlines():
        if re.fullmatch(r"[EDARBW] \d+ \d+ \d+( \d+)?", line):
            kind, *rest = line.split()
            events.append((int(rest[0]), kind, int(rest[1]), int(rest[2]), int(rest[3]) if len(rest) > 3 else None))
    events.sort(key=lambda event: event[0])
    lost = sum(map(int, re.findall(r"Lost (\d+) events", text)))
    waiting, done, reused = {}, [], 0
    for stamp, kind, port, switches, thread in events:
        if kind == "E":
            reused += port in waiting
            waiting[port] = {"E": (stamp, switches, thread)}
        elif port in waiting:
            row = waiting[port]
            # The last send that begins before the first one that hands over bytes.
            if kind == "B" or kind not in row:
                row[kind] = (stamp, switches, thread)
            if kind == "W":
                done.append(waiting.pop(port))
    whole = [row for row in done if set("EDARBW") <= set(row)]
    # Each client opens its first connection long before its first request. These are not new connections of a running load.
    new = [row for row in whole if row["D"][0] - row["E"][0] < 1_000_000]
    out = {"established": sum(event[1] == "E" for event in events), "answered": len(done), "complete": len(whole), "new": len(new),
           "unanswered": len(waiting), "reused": reused, "lost": lost}
    if not new:
        return dict(out, error=text[-1500:])
    rows = []
    for row in new:
        time_of = {kind: row[kind][0] / 1000 for kind in "EDARBW"}
        held = max(time_of["A"], time_of["D"])
        rows.append({"accept": held - time_of["D"], "receive": time_of["R"] - held, "answer": time_of["B"] - time_of["R"], "send": time_of["W"] - time_of["B"],
                     "whole": time_of["B"] - time_of["D"], "switches": row["B"][1] - row["D"][1], "same_thread": row["A"][2] == row["R"][2]})
    rows.sort(key=lambda row: row["whole"])
    slow = rows[-max(len(rows) // 10, 1):]
    out["stages"] = {stage: spread([row[stage] for row in rows]) for stage in STAGES}
    out["slowest_tenth"] = {stage: round(sum(row[stage] for row in slow) / len(slow), 1) for stage in (*STAGES, "switches")}
    out["switches"] = spread([row["switches"] for row in rows])
    out["same_thread"] = round(sum(row["same_thread"] for row in rows) / len(rows), 3)
    return out


def main():
    binaries, raw, repetitions, runner = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
    raw.mkdir(parents=True, exist_ok=True)
    place = g.layouts()["one"]
    names = [f"{server}/{mode}" for server in SERVERS for mode in ("plain", "traced")]
    row = (runner - 1) * 3
    for repetition in range(repetitions):
        for share in (14000, 24000) if repetition % 2 else (24000, 14000):
            for name in g.balanced(names, row):
                server, mode = name.split("/")
                watch = tracer(place[0], place[1].split(",")[-1]) if mode == "traced" else None
                sample = g.measure(str(binaries / "client"), str(binaries / server), place, 1024, 64, share, total=65536, watch=watch)
                if watch:
                    text = sample["trace"]
                    with gzip.open(raw / f"{server}-{share}-{repetition}.txt.gz", "wt") as file:
                        file.write(text)
                    sample["trace"] = analyze(text)
                print(json.dumps(dict(kind="fixed", place="one", mode=mode, server=server, clients=1024, batch=64, share=share, repetition=repetition, **sample)), flush=True)
            row += 1


if __name__ == "__main__":
    main()

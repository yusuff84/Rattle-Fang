"""One server CPU, one request per connection, no fixed rate: where does a new connection wait? Each server runs with the tracer and without it.
Arguments: folder of the binaries, repetitions, runner."""
import json, math, os, re, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import gap_common as g

SERVERS = ("due", "flow", "flowy", "fresh", "freshy", "axum")


def tracer(cpu, spare):
    def start(port):
        name = tempfile.mktemp(prefix="trace-")
        sink, out = open(name, "w"), open(name)
        process = subprocess.Popen(["taskset", "-c", spare, "sudo", "env", "BPFTRACE_PERF_RB_PAGES=4096", "bpftrace", str(HERE / "new.bt"), str(port), cpu],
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
    return [round(ordered[math.ceil(len(ordered) * q) - 1], 1) for q in (0.5, 0.9, 0.99, 0.999)] + [round(sum(ordered) / len(ordered), 1)]


def analyze(text):
    """Times in microseconds: 50th, 90th, 99th and 99.9th percentile and the mean."""
    rows = []
    for line in text.splitlines():
        if re.fullmatch(r"N \d+ \d+ \d+ \d+ \d+ [01]", line):
            stamp, since, arrived, accepted, switches, same = map(int, line.split()[1:])
            rows.append(dict(sent=stamp / 1000, established=since / 1000, arrived=arrived / 1000, accepted=accepted / 1000, switches=switches, same=same))
    out = dict(connections=len(rows), lost=sum(map(int, re.findall(r"Lost (\d+) events", text))))
    if len(rows) < 1000:
        return dict(out, error=text[-1500:])
    # How many later requests overtake this one.
    for rank, row in enumerate(sorted(rows, key=lambda row: row["sent"])): row["served"] = rank
    for rank, row in enumerate(sorted(rows, key=lambda row: row["sent"] - row["arrived"])): row["late"] = row["served"] - rank
    for row in rows:
        row["early"] = row["accepted"] > row["arrived"]
        row["queue"] = max(row["arrived"] - row["accepted"], 0)
        row["held"] = min(row["arrived"], row["accepted"])
        row["client"] = row["established"] - row["arrived"]
    names = ("arrived", "queue", "held", "client", "established", "late", "switches")
    out["all"] = {name: spread([row[name] for row in rows]) for name in names}
    out["early"] = round(sum(row["early"] for row in rows) / len(rows), 4)
    out["same"] = round(sum(row["same"] for row in rows) / len(rows), 4)
    out["switched"] = round(sum(row["same"] and not row["early"] and row["switches"] > 0 for row in rows) / len(rows), 4)
    for part in ("arrived", "established"):
        slow = sorted(rows, key=lambda row: row[part])[-max(len(rows) // 100, 1):]
        out[f"slow_{part}"] = {name: round(sum(row[name] for row in slow) / len(slow), 1) for name in names} | {
            name: round(sum(row[name] for row in slow) / len(slow), 3) for name in ("early", "same")}
    for early in (False, True):
        some = [row for row in rows if row["early"] == early]
        if len(some) >= 100: out["accepted early" if early else "accepted later"] = {name: spread([row[name] for row in some]) for name in ("arrived", "held", "established", "late")}
    # The time between two responses tells when the server did something else.
    stamps = sorted(row["sent"] for row in rows)
    out["gaps"] = spread([b - a for a, b in zip(stamps, stamps[1:])])
    return out


def load(client, port, cpus, clients, batch, total, rate=0, extra=(), env=None):
    """Like the one of gap_common, but it splits the latency into the time until the connection is open and the rest."""
    with tempfile.TemporaryFile("w+") as out:
        process = subprocess.Popen(["taskset", "-c", cpus, client, "-port", str(port), "-clients", str(clients), "-requests", str(total // clients), "-batch", str(batch)], stdout=out)
        _, status, usage = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
        out.seek(0)
        report = json.load(out)
    seconds, count = report["elapsed_ns"] / 1e9, len(report["latency_ns"])
    latency, dial = report["latency_ns"], report.get("dial_ns") or []
    row = dict(errors=len(report["errors"]), rps=round(count / seconds), client_us=round((usage.ru_utime + usage.ru_stime) / count * 1e6, 2))
    if not report["errors"]:
        row["latency_us"] = spread([value / 1000 for value in latency])
        if len(dial) == count and all(dial):
            row["dial_us"], row["after_dial_us"] = spread([value / 1000 for value in dial]), spread([(a - b) / 1000 for a, b in zip(latency, dial)])
    return seconds, count, row


def main():
    g.load = load
    binaries, repetitions, runner = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    place = g.layouts()["one"]
    # The newest builds may not be ready yet.
    servers = [server for server in SERVERS if (binaries / server).exists()]
    print("servers", servers, flush=True)
    names = [f"{server}/{mode}" for server in servers for mode in ("plain", "traced")]
    for repetition in range(repetitions):
        for name in g.balanced(names, (runner - 1) * repetitions + repetition):
            server, mode = name.split("/")
            watch = tracer(place[0], place[1].split(",")[-1]) if mode == "traced" else None
            sample = g.measure(str(binaries / "client"), str(binaries / server), place, 256, 1, 0, total=65536, watch=watch)
            if watch: sample["trace"] = analyze(sample["trace"])
            print(json.dumps(dict(kind="free", place="one", mode=mode, server=server, clients=256, batch=1, share=0, rate=0, repetition=repetition, **sample)), flush=True)


if __name__ == "__main__":
    main()

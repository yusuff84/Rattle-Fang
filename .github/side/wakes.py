"""Few clients at shares of the capacity on separate CPUs: who wakes whom, and what does a send cost? Arguments: directory with the binaries, repetitions, number of this runner, servers."""
import json, os, re, statistics, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import gap_common as g

# The threads of the client, of Fang and of Axum.
KNOWN = ("client", "server", "tokio-rt-worker")
CLIENTS, BATCH, TOTAL, CALIBRATIONS = 16, 64, 65536, 3  # A client sends at most 4,096 requests.
SHARES = (50, 65, 80)  # Percent of the capacity. The tracer needs some CPU time of its own.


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


def wakes(text):
    out = {"wakes": {}, "send_us": {}, "sends": {}}
    for waker, woken, count in re.findall(r"^@wakes\[(.+), (.+)\]: (\d+)$", text, re.M):
        if waker in KNOWN and woken in KNOWN:
            out["wakes"][f"{waker}>{woken}"] = int(count)
    for name, program, value in re.findall(r"^@(send_ns|send_count)\[(.+)\]: (\d+)$", text, re.M):
        if program in KNOWN:
            out["send_us" if name == "send_ns" else "sends"][program] = int(value) / (1000 if name == "send_ns" else 1)
    return out if out["wakes"] and out["send_us"] else {"error": text[-1500:]}


def main():
    binaries, repetitions, runner, names = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4:]
    place = g.layouts()["split"]
    modes = {"control": (None, None), "wakes": (tracer("wakes.bt"), wakes)}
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
                for name in g.balanced(names, runner * repetitions + repetition + cell):
                    row = g.measure(f"{binaries}/client", f"{binaries}/{name}", place, CLIENTS, BATCH, rate, total=TOTAL, watch=watch)
                    if read:
                        row["trace"] = read(row["trace"])
                    print(json.dumps(dict(kind="wakes", server=name, place="split-wakes", clients=CLIENTS, batch=BATCH, share=share, rate=rate, mode=mode,
                                          repetition=repetition, **row)), flush=True)


if __name__ == "__main__":
    main()

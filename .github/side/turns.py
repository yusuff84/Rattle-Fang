"""A handler that has always been fast turns slow for a while. How long do requests wait until the workers know it? Arguments: binaries, repetitions, number of this runner."""
import json, math, os, subprocess, sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# Placement, requests per second, microseconds that a slow handler sleeps, after how many requests this happens again, and how many handlers in a row are slow.
CASES = [("one", 12000, 100, 6000, 240), ("one", 12000, 30, 6000, 240), ("one", 12000, 1000, 6000, 240), ("split", 24000, 100, 12000, 480), ("split", 24000, 1000, 12000, 480)]
CLIENTS, BATCH = 64, 64


def load(client, port, cpus, clients, batch, total, rate=0, extra=(), env=None):
    """Like the one of gap_common, but with the longest exchange of every period, in milliseconds."""
    with tempfile.TemporaryFile("w+") as out:
        subprocess.run(["taskset", "-c", cpus, client, "-port", str(port), "-clients", str(clients), "-requests", str(total // clients), "-batch", str(batch), "-rate", str(rate)], stdout=out, check=True)
        out.seek(0)
        report = json.load(out)
    seconds, count = report["elapsed_ns"] / 1e9, len(report["latency_ns"])
    row = {"errors": len(report["errors"]), "rps": round(count / seconds)}
    if rate and not report["errors"]:
        # The clients take turns. Without the delays of the client and the connect.
        per, exchange = total // clients, [0.0] * count
        for i, (latency, *parts) in enumerate(zip(report["latency_ns"], report["blocked_ns"], report["late_ns"], report["dial_ns"])):
            exchange[i % per * clients + i // per] = (latency - sum(parts)) / 1e6
        periods = [exchange[i:i + PERIOD] for i in range(0, count - PERIOD + 1, PERIOD)]
        latency = sorted(report["latency_ns"])
        row.update({f"p{q}_ms": latency[math.ceil(count * q / 100) - 1] / 1e6 for q in (50, 95, 99, 99.9)},
                   peaks=[round(max(period), 3) for period in periods], late=[sum(time >= 1 for time in period) for period in periods])
    return seconds, count, row


binaries, repetitions, runner = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
names, places = ["due", "copy", "old", "new"], g.layouts()
g.load = load
for repetition in range(repetitions):
    for cell, (place, rate, sleep, PERIOD, run) in enumerate(CASES):
        for name in g.balanced(names, runner * repetitions + repetition + cell):
            command = f"{binaries}/{name} --spin-us={sleep} --sleep --spin-every={PERIOD} --spin-run={run}"
            row = g.measure(f"{binaries}/client", command, places[place], CLIENTS, BATCH, rate, total=PERIOD * 16)
            print(json.dumps(dict(kind="fixed", server=name, place=f"{place}-turns{sleep}", clients=CLIENTS, batch=BATCH, share=rate, rate=rate, repetition=repetition, **row)), flush=True)

"""16 connections at shares of the capacity, with three clients: does the tail belong to the server or to the threads of the client?
Arguments: directory with the binaries, repetitions, number of this runner, servers.
go: the official client. short: the same program with a time slice of 0.1 ms for its threads. exact: one thread per CPU that never sleeps."""
import json, os, statistics, subprocess, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

CONNECTIONS, BATCH, TOTAL, CALIBRATIONS = 16, 64, 65536, 3
SHARES, CLIENTS = (50, 65, 80), ("go", "short", "exact")
SLICE_NS = 100_000


def exact(binaries, name, layout, rate):
    """The same steps as in gap_common.measure, with the exact client."""
    server_cpus, client_cpus = layout
    with tempfile.TemporaryFile("w+") as out:
        server = subprocess.Popen(["taskset", "-c", server_cpus, *g.fresh(f"{binaries}/{name}")], stdin=subprocess.PIPE, stdout=out)
        try:
            while True:
                out.seek(0)
                line = out.read()
                if line.endswith("\n"):
                    break
                if server.poll() is not None:
                    raise RuntimeError(f"server ended with {server.returncode}")
                time.sleep(0.02)
            port = line.split()[1]

            def run(requests):
                command = ["taskset", "-c", client_cpus, f"{binaries}/pulse", port, str(CONNECTIONS), str(BATCH), str(rate), str(requests), str(len(client_cpus.split(",")))]
                done = subprocess.run(command, capture_output=True, text=True)
                if done.returncode:
                    raise RuntimeError(f"{name}@{rate}: {done.stderr}")
                return json.loads(done.stdout)

            run(CONNECTIONS * BATCH * 2)
            cpu, before = g.cpu_seconds(server.pid), g.switches(server.pid)
            row = run(TOTAL)
            row["server_us"] = round((g.cpu_seconds(server.pid) - cpu) / row["requests"] * 1e6, 2)
            row["server_waits"], row["server_preempted"] = (round((b - a) / row["requests"], 3) for a, b in zip(before, g.switches(server.pid)))
            return row
        finally:
            server.stdin.close()
            server.wait(timeout=60)


def main():
    binaries, repetitions, runner, names = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4:]
    place = g.layouts()["split"]
    # The measuring code gives the options of the client after its name.
    short = Path(binaries) / "client-short"
    short.write_text(f'#!/bin/sh\nexec "{binaries}/slice" {SLICE_NS} "{binaries}/client" "$@"\n')
    short.chmod(0o755)
    # Like the official matrix: closed-loop throughput, then the lower of the two medians.
    closed = {name: [] for name in ("base", "axum")}
    for repetition in range(CALIBRATIONS):
        for name in g.balanced(list(closed), runner + repetition):
            closed[name].append(g.measure(f"{binaries}/client", f"{binaries}/{name}", place, CONNECTIONS, BATCH, 0, total=TOTAL)["rps"])
    capacity = min(statistics.median(values) for values in closed.values())
    print(json.dumps({"capacity": capacity, "closed": closed}), flush=True)
    for repetition in range(repetitions):
        for cell, share in enumerate(SHARES):
            rate = round(capacity * share / 100)
            for client in g.balanced(CLIENTS, runner * repetitions + repetition + cell):
                for name in g.balanced(names, runner * repetitions + repetition + cell):
                    if client == "exact":
                        row = exact(binaries, name, place, rate)
                    else:
                        row = g.measure(f"{binaries}/client" if client == "go" else str(short), f"{binaries}/{name}", place, CONNECTIONS, BATCH, rate, total=TOTAL)
                    print(json.dumps(dict(kind="clients", client=client, server=name, place=f"split-{client}", clients=CONNECTIONS, batch=BATCH, share=share, rate=rate,
                                          repetition=repetition, **row)), flush=True)


main()

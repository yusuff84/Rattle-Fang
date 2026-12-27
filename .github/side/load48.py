"""Load that needs more than one CPU of the server, but not all of them. Arguments: binaries, repetitions, number of this runner, optionally the servers."""
import json, os, statistics, subprocess, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

BINARIES, REPETITIONS, RUNNER = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
PLACES, NAMES = g.layouts(), sys.argv[4].split(",") if len(sys.argv) > 4 else ["due", "copy", "full", "axum"]
PLACES["three"] = PLACES["one"][::-1]
SECONDS = 3
# The place and the share of the highest rate that the first server has reached there, at 64 connections with 64 requests each.
RATES = [("split", 0.5), ("split", 0.65), ("split", 0.8), ("split", 0.9), ("three", 0.6), ("three", 0.8)]
# The place and the number of connections that always have one request on its way.
LOOPS = [("split", 4), ("split", 8), ("split", 12), ("split", 16), ("split", 24), ("split", 32), ("three", 8), ("three", 16), ("three", 32)]


def sample(name, place, arguments, warm, count):
    """Start the server, run the client twice and take the second result. The same steps as in gap_common.measure."""
    server_cpus, client_cpus = PLACES[place]
    with tempfile.TemporaryFile("w+") as out:
        server = subprocess.Popen(["taskset", "-c", server_cpus, f"{BINARIES}/{name}"], stdin=subprocess.PIPE, stdout=out)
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
                command = ["taskset", "-c", client_cpus] + arguments(port, str(requests), str(len(client_cpus.split(","))))
                before = os.times()
                done = subprocess.run(command, capture_output=True, text=True)
                after = os.times()
                if done.returncode:
                    raise RuntimeError(f"{name} {place} {command}: {done.stderr}")
                return json.loads(done.stdout), after.children_user + after.children_system - before.children_user - before.children_system

            run(warm)
            steal = g.stolen(server_cpus), g.stolen(client_cpus)
            cpu, before = g.cpu_seconds(server.pid), g.switches(server.pid)
            row, spent = run(count)
            count, seconds = row["requests"], row["seconds"]
            row["server_steal"], row["client_steal"] = (round((g.stolen(cpus) - was) / seconds, 4) for cpus, was in zip((server_cpus, client_cpus), steal))
            row["server_us"] = round((g.cpu_seconds(server.pid) - cpu) / count * 1e6, 2)
            row["server_cpus"] = round(row["server_us"] * count / seconds / 1e6, 3)
            row["client_us"] = round(spent / count * 1e6, 2)
            row["server_waits"], row["server_preempted"] = (round((b - a) / count, 3) for a, b in zip(before, g.switches(server.pid)))
            return row
        finally:
            server.stdin.close()
            server.wait(timeout=60)


def storm(name, place, connections, count):
    def arguments(port, requests, threads):
        return [f"{BINARIES}/storm", port, str(connections), "64", requests, threads, "0", "1"]
    return sample(name, place, arguments, connections * 128, count)


def pulse(name, place, rate):
    def arguments(port, requests, threads):
        return [f"{BINARIES}/pulse", port, "64", "64", str(rate), requests, threads]
    return sample(name, place, arguments, max(8192, rate // 4), int(rate * SECONDS))


def say(**row):
    print(json.dumps(row), flush=True)


highest = {}
for place in ("split", "three"):
    rows = [storm(NAMES[0], place, 64, 131072) for _ in range(3)]
    highest[place] = statistics.median(row["rps"] for row in rows)
    say(kind="highest", place=place, rps=round(highest[place]), server_cpus=statistics.median(row["server_cpus"] for row in rows))
for repetition in range(REPETITIONS):
    for number, (place, share) in enumerate(RATES):
        for name in g.balanced(NAMES, RUNNER * REPETITIONS + repetition + number):
            rate = round(highest[place] * share / 100) * 100
            say(**dict(kind="pulse", server=name, place=place, clients=64, batch=64, share=share, rate=rate, repetition=repetition, **pulse(name, place, rate)))
    for number, (place, connections) in enumerate(LOOPS):
        for name in g.balanced(NAMES, RUNNER * REPETITIONS + repetition + number):
            say(**dict(kind="free", server=name, place=place, clients=connections, batch=64, share=0, repetition=repetition, **storm(name, place, connections, 98304)))

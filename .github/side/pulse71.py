"""A constant rate from a client that never sleeps. Arguments: binaries, repetitions, number of this runner, optionally the servers and the seconds of a sample."""
import json, os, subprocess, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

BINARIES, REPETITIONS, RUNNER = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
PLACES, NAMES = g.layouts(), sys.argv[4].split(",") if len(sys.argv) > 4 else None
SECONDS = float(sys.argv[5]) if len(sys.argv) > 5 else 4
# The place, connections, requests per connection and requests per second.
CELLS = [("split", 64, 64, 24000), ("split", 64, 64, 50000), ("split", 64, 64, 100000), ("split", 1024, 64, 36000), ("split", 64, 1, 12000), ("split", 64, 1, 24000),
         ("one", 64, 64, 24000), ("one", 64, 64, 50000), ("one", 1024, 64, 17500), ("one", 64, 1, 12000), ("one", 256, 1, 12000)]


def pulse(name, place, clients, batch, rate):
    """The same steps as in gap_common.measure, with the exact client."""
    server_cpus, client_cpus = PLACES[place]
    with tempfile.TemporaryFile("w+") as out:
        server = subprocess.Popen(["taskset", "-c", server_cpus, *g.fresh(f"{BINARIES}/{name}")], stdin=subprocess.PIPE, stdout=out)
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
                command = ["taskset", "-c", client_cpus, f"{BINARIES}/pulse", port, str(clients), str(batch), str(rate), str(requests), str(len(client_cpus.split(",")))]
                done = subprocess.run(command, capture_output=True, text=True)
                if done.returncode:
                    raise RuntimeError(f"{name} {place} {clients}x{batch}@{rate}: {done.stderr}")
                return json.loads(done.stdout)

            run(max(clients * batch * 2, rate // 4))
            steal = g.stolen(server_cpus), g.stolen(client_cpus)
            cpu, before = g.cpu_seconds(server.pid), g.switches(server.pid)
            row = run(int(rate * SECONDS))
            count, seconds = row["requests"], row["seconds"]
            row["server_steal"], row["client_steal"] = (round((g.stolen(cpus) - was) / seconds, 4) for cpus, was in zip((server_cpus, client_cpus), steal))
            row["server_us"] = round((g.cpu_seconds(server.pid) - cpu) / count * 1e6, 2)
            row["server_waits"], row["server_preempted"] = (round((b - a) / count, 3) for a, b in zip(before, g.switches(server.pid)))
            return row
        finally:
            server.stdin.close()
            server.wait(timeout=60)


for repetition in range(REPETITIONS):
    for number, (place, clients, batch, rate) in enumerate(CELLS):
        for name in g.balanced(NAMES or g.arms(place, True), RUNNER * REPETITIONS + repetition + number):
            row = pulse(name, place, clients, batch, rate)
            print(json.dumps(dict(kind="pulse", server=name, place=place, clients=clients, batch=batch, share=rate, repetition=repetition, **row)), flush=True)

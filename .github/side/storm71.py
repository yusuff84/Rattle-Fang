"""Full load from a client that has no runtime. The connections start together, or staggered. Arguments: binaries, repetitions, number of this runner."""
import json, os, statistics, subprocess, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

BINARIES, REPETITIONS, RUNNER = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
PLACES, NAMES = g.layouts(), sys.argv[4].split(",") if len(sys.argv) > 4 else None
# The place, connections, requests per connection and whether the load is staggered.
CELLS = [("split", 8, 64, 1), ("split", 64, 64, 1), ("split", 256, 64, 1), ("split", 256, 64, 0), ("split", 1024, 64, 1), ("split", 256, 1, 0), ("one", 64, 64, 1), ("one", 256, 64, 1), ("one", 256, 64, 0), ("one", 1024, 64, 1), ("one", 256, 1, 0), ("three", 32, 64, 1)]
PLACES["three"] = PLACES["one"][::-1]


def storm(name, place, clients, batch, total, staggered):
    """The same steps as in gap_common.measure, with the client in C."""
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
                command = ["taskset", "-c", client_cpus, f"{BINARIES}/storm", port, str(clients), str(batch), str(requests), str(len(client_cpus.split(","))), "0", "1", str(staggered)]
                before = os.times()
                done = subprocess.run(command, check=True, capture_output=True, text=True)
                after = os.times()
                return json.loads(done.stdout), after.children_user + after.children_system - before.children_user - before.children_system

            run(clients * batch * 2)
            cpu, before, main = g.cpu_seconds(server.pid), g.switches(server.pid), g.main_thread(server.pid)
            row, spent = run(total)
            count = row["requests"]
            row["client_us"] = round(spent / count * 1e6, 2)
            row["main_us"], row["main_slices"] = ((b - a) / scale / row["seconds"] for a, b, scale in zip(main, g.main_thread(server.pid), (1000, 1)))
            row["server_us"] = round((g.cpu_seconds(server.pid) - cpu) / count * 1e6, 2)
            row["server_waits"], row["server_preempted"] = (round((b - a) / count, 3) for a, b in zip(before, g.switches(server.pid)))
            return row
        finally:
            server.stdin.close()
            server.wait(timeout=60)


for repetition in range(REPETITIONS):
    for number, (place, clients, batch, staggered) in enumerate(CELLS):
        label = f"{place}-{'staggered' if staggered else 'together'}"
        for name in g.balanced(NAMES or g.arms(place, True), RUNNER * REPETITIONS + repetition + number):
            row = storm(name, place, clients, batch, 65536 if batch == 1 else 262144 if clients < 1024 else 393216, staggered)
            print(json.dumps(dict(kind="free", server=name, place=label, clients=clients, batch=batch, share=0, repetition=repetition, **row)), flush=True)

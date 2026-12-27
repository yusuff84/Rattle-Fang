"""One request per connection without a limit, from the client of the project and from one that has no runtime. Arguments: binaries, repetitions, number of this runner."""
import json, os, statistics, subprocess, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

BINARIES, REPETITIONS, RUNNER = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
PLACES, NAMES = g.layouts(), ["due", "copy", "fair", "stand", "axum"]
CELLS = [("one", 256, 1), ("one", 64, 1), ("split", 256, 1), ("one", 256, 64)]


def storm(name, place, clients, batch, total):
    """The same steps as in gap_common.measure, with the client in C."""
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
                command = ["taskset", "-c", client_cpus, f"{BINARIES}/storm", port, str(clients), str(batch), str(requests), str(len(client_cpus.split(",")))]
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
    for number, (place, clients, batch) in enumerate(CELLS):
        total = 49152 if batch == 1 else 196608
        for step, client in enumerate(("go", "c")):
            for name in g.balanced(NAMES, RUNNER * REPETITIONS + repetition + number + step):
                row = storm(name, place, clients, batch, total) if client == "c" else g.measure(f"{BINARIES}/client", f"{BINARIES}/{name}", PLACES[place], clients, batch, 0, total=total)
                print(json.dumps(dict(kind="free", server=name, place=f"{place}-{client}", clients=clients, batch=batch, share=0, repetition=repetition, **row)), flush=True)

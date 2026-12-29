"""Another program on every CPU of the server never sleeps. It is in the scheduling group of the server, or in one of its own, as in
another container. Arguments: binaries, part (one or two), repetitions, number of this runner."""
import json, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per connection, share of the capacity of the slower of master and Axum, or 0 for no limit
CELLS = [(64, 64, 0.4), (64, 64, 0.7), (1024, 64, 0.7), (256, 1, 0.7), (64, 64, 0), (1024, 64, 0)]


def say(**row):
    print(json.dumps(row), flush=True)


def neighbor(cpus, is_apart):
    def start(_):
        processes = [subprocess.Popen(["taskset", "-c", cpu, "sh", "-c", "while :; do :; done"]) for cpu in cpus.split(",")]
        for process in processes if is_apart else ():
            subprocess.run(["sudo", "tee", "/sys/fs/cgroup/neighbor/cgroup.procs"], input=str(process.pid), text=True, check=True, stdout=subprocess.DEVNULL)
        for process in processes:
            with open(f"/proc/{process.pid}/cgroup") as group:
                assert (group.read().strip() == "0::/neighbor") == is_apart

        def end():
            for process in processes:
                assert process.poll() is None
                process.kill()
                process.wait()
        return end
    return start


binaries, part, repetitions, runner = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
place = g.layouts()[{"one": "one", "two": "split"}[part]]
names = ["base", "due", *(["single"] if part == "one" else []), "pace", "axum"]
client, capacity = f"{binaries}/client", {}
modes = {"same": neighbor(place[0], False), "apart": neighbor(place[0], True)}
for mode, watch in modes.items():
    for clients, batch in dict.fromkeys(cell[:2] for cell in CELLS if cell[2]):
        rates = {name: statistics.median(g.measure(client, f"{binaries}/{name}", place, clients, batch, 0, total=65536, watch=watch)["rps"] for _ in range(3))
                 for name in ("base", "axum")}
        capacity[mode, clients, batch] = min(rates.values())
        say(kind="capacity", place=f"{mode}-{part}", clients=clients, batch=batch, **rates)
for repetition in range(repetitions):
    for cell, (clients, batch, share) in enumerate(CELLS):
        for mode, watch in modes.items():
            rate = int(capacity[mode, clients, batch] * share) if share else 0
            for name in g.balanced(names, runner * repetitions + repetition + cell):
                row = g.measure(client, f"{binaries}/{name}", place, clients, batch, rate, total=65536, watch=watch)
                row.pop("trace", None)
                say(kind="fixed" if share else "free", server=name, place=f"{mode}-{part}", clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)

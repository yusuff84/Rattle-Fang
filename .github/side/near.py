"""Another program on every CPU of the server never sleeps. Arguments: binaries, part (one, two or three), repetitions,
number of this runner."""
import json, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per connection, share of the capacity of the slower of master and Axum, or 0 for no limit
CELLS = {"one": [(64, 64, 0.4), (64, 64, 0.7), (64, 64, 0.85), (1024, 64, 0.7), (1024, 64, 0.85), (256, 1, 0.7), (64, 64, 0), (1024, 64, 0)],
         "two": [(64, 64, 0.4), (64, 64, 0.7), (1024, 64, 0.4), (1024, 64, 0.7), (256, 1, 0.7), (64, 64, 0)],
         "three": [(64, 64, 0.4), (64, 64, 0.7), (1024, 64, 0.7), (256, 1, 0.6), (64, 64, 0)]}


def say(**row):
    print(json.dumps(row), flush=True)


def loops(cpus):
    """One program that never sleeps on each CPU of the server."""
    return [subprocess.Popen(["taskset", "-c", cpu, "sh", "-c", "while :; do :; done"]) for cpu in cpus.split(",")]


def neighbor(cpus):
    def start(_):
        processes = loops(cpus)

        def end():
            for process in processes:
                process.kill()
                process.wait()
        return end
    return start


binaries, part, repetitions, runner = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
found = g.layouts()
place = {"one": found["one"], "two": found["split"], "three": found["one"][::-1]}[part]
names = ["base", "due", "copy", *(["single"] if part == "one" else []), "pace", "axum"]
client, capacity, watch = f"{binaries}/client", {}, neighbor(place[0])
for clients, batch in dict.fromkeys(cell[:2] for cell in CELLS[part] if cell[2]):
    rates = {name: statistics.median(g.measure(client, f"{binaries}/{name}", place, clients, batch, 0, total=65536, watch=watch)["rps"] for _ in range(3))
             for name in ("base", "axum")}
    capacity[clients, batch] = min(rates.values())
    say(kind="capacity", place=f"near-{part}", clients=clients, batch=batch, **rates)
for repetition in range(repetitions):
    for cell, (clients, batch, share) in enumerate(CELLS[part]):
        rate = int(capacity[clients, batch] * share) if share else 0
        for name in g.balanced(names, runner * repetitions + repetition + cell):
            row = g.measure(client, f"{binaries}/{name}", place, clients, batch, rate, total=65536, watch=watch)
            row.pop("trace", None)
            say(kind="fixed" if share else "free", server=name, place=f"near-{part}", clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)

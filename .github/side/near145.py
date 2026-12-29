"""Does a worker that is one too many cost less if it yields less often while another program shares its CPU? Arguments: binaries, part, repetitions, number of this runner."""
import json, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

ARMS = {"one": ["base", "due", "single", "pace", "late7", "fair", "duefair", "axum"],
        "two": ["base", "due", "pace", "late7", "fair", "duefair", "axum"],
        "three": ["base", "due", "pace", "late7", "fair", "axum"],
        "alone": ["base", "due", "single", "pace", "late7", "fair", "duefair", "axum"],
        "pair": ["base", "due", "pace", "late7", "fair", "axum"],
        "split": ["base", "due", "pace", "late7", "fair", "axum"],
        "shared": ["base", "due", "copy", "pace", "fair", "duefair", "axum"]}
# clients, requests per connection, share of the capacity of the slower of master and Axum, or 0 for no limit
CELLS = {"one": [(64, 64, 0.4), (64, 64, 0.7), (64, 64, 0.85), (1024, 64, 0.7), (1024, 64, 0.85), (256, 1, 0.7), (64, 64, 0), (1024, 64, 0)],
         "two": [(64, 64, 0.4), (64, 64, 0.7), (1024, 64, 0.4), (1024, 64, 0.7), (256, 1, 0.7), (64, 64, 0), (1024, 64, 0)],
         "three": [(64, 64, 0.4), (64, 64, 0.7), (1024, 64, 0.7), (256, 1, 0.6), (64, 64, 0)],
         "alone": [(64, 64, 0.65), (64, 64, 0.8), (256, 64, 0.8), (1024, 64, 0.65), (1024, 64, 0.8), (256, 1, 0.6), (64, 64, 0), (1024, 64, 0), (64, 1, 0), (256, 1, 0)],
         "pair": [(64, 64, 0.5), (64, 64, 0.8), (1024, 64, 0.65), (256, 1, 0.6), (64, 64, 0), (1024, 64, 0), (256, 1, 0)],
         "split": [(64, 64, 0.5), (64, 64, 0.8), (256, 64, 0.65), (1024, 64, 0.8), (256, 1, 0.6), (64, 64, 0), (1024, 64, 0), (256, 1, 0)],
         "shared": [(64, 64, 0.5), (64, 64, 0.8), (256, 64, 0.65), (1024, 64, 0.5), (1024, 64, 0.8), (16, 64, 0.65), (256, 1, 0.6), (1024, 1, 0.6),
                    (16, 64, 0), (64, 64, 0), (256, 64, 0), (1024, 64, 0), (256, 1, 0)]}


def say(**row):
    print(json.dumps(row), flush=True)


def neighbor(cpus):
    """On every CPU of the server another program that never sleeps."""
    def start(_):
        processes = [subprocess.Popen(["taskset", "-c", cpu, "sh", "-c", "while :; do :; done"]) for cpu in cpus.split(",")]

        def end():
            for process in processes:
                process.kill()
                process.wait()
        return end
    return start


binaries, part, repetitions, runner = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
found = g.layouts()
place = {"one": found["one"], "two": found["split"], "three": found["one"][::-1], "alone": found["one"], "pair": (found["split"][0], found["split"][0]), "split": found["split"], "shared": found["shared"]}[part]
client, names, capacity = f"{binaries}/client", ARMS[part], {}
watch = neighbor(place[0]) if part in ("one", "two", "three") else None
for clients, batch in dict.fromkeys(cell[:2] for cell in CELLS[part] if cell[2]):
    rates = {name: statistics.median(g.measure(client, f"{binaries}/{name}", place, clients, batch, 0, total=65536, watch=watch)["rps"] for _ in range(3))
             for name in ("base", "axum")}
    capacity[clients, batch] = min(rates.values())
    say(kind="capacity", place=f"late-{part}", clients=clients, batch=batch, **rates)
for repetition in range(repetitions):
    for cell, (clients, batch, share) in enumerate(CELLS[part]):
        rate = int(capacity[clients, batch] * share) if share else 0
        for name in g.balanced(names, runner * repetitions + repetition + cell):
            row = g.measure(client, f"{binaries}/{name}", place, clients, batch, rate, total=min(65536 if watch or batch == 1 else 131072, clients * 4096), watch=watch)
            row.pop("trace", None)
            say(kind="fixed" if share else "free", server=name, place=f"late-{part}", clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)

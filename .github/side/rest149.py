"""A worker that calls on demand works longer without a break and begins its turn again after a wait: loads without another program. Arguments: binaries, part, repetitions, number of this runner."""
import json, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

NEW = ["fresh1", "fresh2", "fresh4"]
ARMS = {"alone": ["base", "due", "single", "pace", *NEW, "axum"], "pair": ["base", "due", "pace", *NEW, "axum"], "split": ["base", "due", "pace", *NEW, "axum"]}
QUIET = {"one": ["base", "due", "single", "pace", "fresh2", "axum"], "split": ["base", "due", "pace", "fresh2", "axum"]}
# clients, requests per connection, share of the capacity of the slower of master and Axum, or 0 for no limit
CELLS = {"alone": [(64, 64, 0.65), (64, 64, 0.8), (256, 64, 0.8), (1024, 64, 0.65), (1024, 64, 0.8), (256, 1, 0.6), (64, 64, 0), (1024, 64, 0), (64, 1, 0), (256, 1, 0)],
         "pair": [(64, 64, 0.5), (64, 64, 0.8), (1024, 64, 0.65), (256, 1, 0.6), (64, 64, 0), (1024, 64, 0), (256, 1, 0)],
         "split": [(64, 64, 0.5), (64, 64, 0.8), (256, 64, 0.65), (1024, 64, 0.8), (256, 1, 0.6), (64, 64, 0), (1024, 64, 0), (256, 1, 0)]}


def say(**row):
    print(json.dumps(row), flush=True)


def quiet(client, binaries, repetitions, runner):
    """Low rates. The workers call on demand only from about 2,000 reports per second on."""
    places = g.layouts()
    for repetition in range(repetitions):
        for place in ("split", "one"):
            for cell, (clients, rate) in enumerate(((64, 1000), (64, 2500), (64, 8000), (1024, 8000))):
                for name in g.balanced(QUIET[place], runner * repetitions + repetition + cell):
                    row = g.measure(client, f"{binaries}/{name}", places[place], clients, 64, rate, total=rate * 6 // clients * clients)
                    row.pop("trace", None)
                    say(kind="fixed", server=name, place=f"{place}-quiet", clients=clients, batch=64, share=rate, rate=rate, repetition=repetition, **row)


binaries, part, repetitions, runner = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
if part == "quiet":
    quiet(f"{binaries}/client", binaries, repetitions, runner)
    raise SystemExit
found = g.layouts()
place = {"alone": found["one"], "pair": (found["split"][0], found["split"][0]), "split": found["split"]}[part]
client, names, capacity = f"{binaries}/client", ARMS[part], {}
for clients, batch in dict.fromkeys(cell[:2] for cell in CELLS[part] if cell[2]):
    rates = {name: statistics.median(g.measure(client, f"{binaries}/{name}", place, clients, batch, 0, total=65536)["rps"] for _ in range(3))
             for name in ("base", "axum")}
    capacity[clients, batch] = min(rates.values())
    say(kind="capacity", place=f"fresh-{part}", clients=clients, batch=batch, **rates)
for repetition in range(repetitions):
    for cell, (clients, batch, share) in enumerate(CELLS[part]):
        rate = int(capacity[clients, batch] * share) if share else 0
        for name in g.balanced(names, runner * repetitions + repetition + cell):
            row = g.measure(client, f"{binaries}/{name}", place, clients, batch, rate, total=min(65536 if batch == 1 else 131072, clients * 4096))
            row.pop("trace", None)
            say(kind="fixed" if share else "free", server=name, place=f"fresh-{part}", clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)

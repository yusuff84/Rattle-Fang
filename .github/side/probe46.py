"""Accepts by the workers on two and on three CPUs. Arguments: binaries, repetitions, number of this runner."""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

BINARIES, REPETITIONS, RUNNER = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
CLIENT, PLACES = f"{BINARIES}/client", g.layouts()


def say(**row):
    print(json.dumps(row), flush=True)


def one(name, command, place, label, clients, batch, share, rate, total, repetition, watch=None):
    row = g.measure(CLIENT, command, PLACES[place], clients, batch, rate, total=total // clients * clients, keep=True, watch=watch)
    row.pop("sent")
    # The builds that call on demand tell how long they did so and what ended it.
    for line in row.pop("output").splitlines():
        if line.startswith("pace "):
            row["pace"] = [int(x) for x in line.split()[1:]]
    if "trace" in row:
        row["watched"] = row.pop("trace")
    say(kind="fixed" if rate else "free", server=name, place=label, clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)


def sweep(place, names, cells):
    for repetition in range(REPETITIONS):
        for number, (clients, batch, rate) in enumerate(cells):
            for name in g.balanced(names, RUNNER * REPETITIONS + repetition + number):
                one(name, f"{BINARIES}/{name}", place, place, clients, batch, rate, rate, min(262144, rate * 6) if rate else 65536 if batch == 1 else 262144, repetition)


PLACES["three"] = PLACES["one"][::-1]
NAMES = ["full", "twin", "broad", "due", "axum"]
for place, cells in (("split", [(64, 64, 36000), (1024, 64, 50000), (64, 1, 12000), (256, 1, 0), (256, 64, 0)]), ("three", [(64, 64, 36000), (64, 1, 12000)])):
    sweep(place, NAMES, cells)

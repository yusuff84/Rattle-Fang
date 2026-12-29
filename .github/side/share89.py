"""16 clients at shares of what the runner can do, and with the server on two physical cores. Arguments: directory with the binaries, repetitions, number of this runner, servers."""
import json, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

CLIENTS, BATCH, CALIBRATIONS = 16, 64, 3
# placement, share of the capacity in percent or requests per second
CELLS = [("split", 50), ("split", 65), ("split", 80), ("cross", 24000)]


def placements():
    server, client = g.layouts()["split"]
    pairs = [cpus.split(",") for cpus in (server, client)]
    # Two threads of one physical core for each side, or one thread of each core.
    return {"split": (server, client), "cross": (f"{pairs[0][0]},{pairs[1][0]}", f"{pairs[0][1]},{pairs[1][1]}")}


def main():
    binaries, repetitions, runner, names = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4:]
    places = placements(); print(json.dumps({"places": places}), flush=True)
    measure = lambda name, place, rate, total: g.measure(f"{binaries}/client", f"{binaries}/{name}", places[place], CLIENTS, BATCH, rate, total=total)
    # Like the official matrix: closed-loop throughput, then the lower of the two medians.
    closed = {name: [] for name in ("base", "axum")}
    for repetition in range(CALIBRATIONS):
        for name in g.balanced(list(closed), runner + repetition):
            row = measure(name, "split", 0, CLIENTS * 4096)
            closed[name].append(row["rps"])
            print(json.dumps(dict(kind="free", server=name, place="split-capacity", clients=CLIENTS, batch=BATCH, repetition=repetition, **row)), flush=True)
    capacity = min(statistics.median(values) for values in closed.values())
    print(json.dumps({"capacity": capacity, "closed": closed}), flush=True)
    for repetition in range(repetitions):
        for cell, (place, share) in enumerate(CELLS):
            rate = share if share > 100 else round(capacity * share / 100)
            for name in g.balanced(names, runner * repetitions + repetition + cell):
                row = measure(name, place, rate, CLIENTS * 4096)
                print(json.dumps(dict(kind="fixed", server=name, place=f"{place}-share", clients=CLIENTS, batch=BATCH, share=share, rate=rate, repetition=repetition, **row)), flush=True)


main()

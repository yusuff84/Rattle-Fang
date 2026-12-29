"""Servers with few workers, as many as CPUs or a few more. Arguments: binaries, repetitions, number of this runner."""
import json, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# Placement and workers of the server.
POOLS = [("one", 2), ("one", 4), ("split", 2), ("split", 4), ("split", 8)]
# Clients, requests per connection, share of the capacity, or 0 for no limit.
LOADS = [(64, 64, 0.5), (64, 64, 0.8), (1024, 64, 0.65), (256, 1, 0.6), (64, 64, 0)]


def main():
    binaries, repetitions, runner = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    client, places = f"{binaries}/client", g.layouts()
    for place, workers in POOLS:
        commands = {name: f"{binaries}/{name} --pool={workers}" for name in g.arms(place)}
        capacity = {}
        for clients, batch in dict.fromkeys(load[:2] for load in LOADS if load[2]):
            capacity[clients, batch] = statistics.median(g.measure(client, commands["due"], places[place], clients, batch, 0, total=65536 if batch == 1 else 131072)["rps"] for _ in range(3))
        for repetition in range(repetitions):
            for cell, (clients, batch, share) in enumerate(LOADS):
                rate = int(capacity[clients, batch] * share) if share else 0
                for name in g.balanced(list(commands), runner * repetitions + repetition + cell):
                    row = g.measure(client, commands[name], places[place], clients, batch, rate, total=65536 if batch == 1 else 131072)
                    print(json.dumps(dict(kind="fixed" if share else "free", server=name, place=f"{place}-pool{workers}", clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)), flush=True)


main()

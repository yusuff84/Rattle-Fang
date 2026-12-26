"""New connections at equal rates, and every placement without a rate. Arguments: directory with the binaries, repetitions."""
import json, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

SIZES = (64, 256, 1024)
# place, clients, requests per connection, share of the capacity of the slower server
FIXED = [("one", clients, 1, share) for clients in SIZES for share in (0.6, 0.8)] + \
        [("shared", 64, 1, 0.8), ("shared", 256, 1, 0.8), ("split", 64, 1, 0.6), ("split", 256, 1, 0.8)]
FREE = [("one", clients, batch) for clients in SIZES for batch in (1, 64)] + [("shared", 64, 1), ("shared", 256, 1), ("split", 256, 1)]
NAMES = ("due", "same", "accept", "axum")


def main():
    binaries, repetitions = Path(sys.argv[1]), int(sys.argv[2])
    client, servers = str(binaries / "client"), {name: str(binaries / name) for name in NAMES}
    places, names, capacity = g.layouts(), list(NAMES), {}
    for place, clients, batch in dict.fromkeys(cell[:3] for cell in FIXED):
        found = {name: statistics.median(g.measure(client, servers[name], places[place], clients, batch, 0, total=65536)["rps"] for _ in range(3))
                 for name in ("due", "axum")}
        capacity[place, clients, batch] = min(found.values())
        print(json.dumps(dict(kind="capacity", place=place, clients=clients, batch=batch, **found)), flush=True)
    for repetition in range(repetitions):
        turn = repetition % len(names)
        order = names[turn:] + names[:turn]
        order = order if repetition % 2 else order[::-1]
        for place, clients, batch, share in FIXED:
            rate = int(capacity[place, clients, batch] * share)
            for name in order:
                # A pause of the machine should not decide P99 alone, so these samples last several seconds.
                row = g.measure(client, servers[name], places[place], clients, batch, rate, total=196608 if place == "one" else 131072)
                print(json.dumps(dict(kind="fixed", server=name, place=place, clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)), flush=True)
        for place, clients, batch in FREE:
            for name in order:
                row = g.measure(client, servers[name], places[place], clients, batch, 0, total=65536 if batch == 1 else 196608)
                print(json.dumps(dict(kind="free", server=name, place=place, clients=clients, batch=batch, repetition=repetition, **row)), flush=True)


main()

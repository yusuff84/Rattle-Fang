"""Which way to accept connections keeps the tail low? One Fang binary with switches, and Axum."""
import json, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# place, clients, requests per connection, share of the capacity of the slower server
FIXED = [("one", 1024, 64, 0.5), ("one", 1024, 64, 0.65), ("one", 1024, 64, 0.8), ("split", 64, 64, 0.8), ("split", 256, 64, 0.8),
         ("split", 1024, 64, 0.8), ("shared", 256, 64, 0.8), ("shared", 64, 1, 0.6), ("split", 64, 1, 0.6), ("one", 256, 1, 0.6)]
FREE = [("shared", 64, 1), ("shared", 256, 1), ("shared", 1024, 1), ("split", 64, 1), ("split", 256, 1), ("one", 256, 1), ("shared", 1024, 64), ("one", 1024, 64)]
SWITCHES = {"one": 1, "batch": 3, "edge": 6, "edgebatch": 7, "edgepark": 8}


def main():
    client, fang, axum, repetitions = *sys.argv[1:4], int(sys.argv[4])
    places = g.layouts()
    servers = {"base": fang, **{name: f"{fang} --accept={number}" for name, number in SWITCHES.items()}, "axum": axum}
    names, capacity = list(servers), {}
    total = lambda batch: 65536 if batch == 1 else 131072
    for place, clients, batch in dict.fromkeys(cell[:3] for cell in FIXED):
        found = {name: statistics.median(g.measure(client, servers[name], places[place], clients, batch, 0, total=total(batch))["rps"] for _ in range(3))
                 for name in ("base", "axum")}
        capacity[place, clients, batch] = min(found.values())
        print(json.dumps(dict(kind="capacity", place=place, clients=clients, batch=batch, **found)), flush=True)
    for repetition in range(repetitions):
        turn = repetition * 3 % len(names)
        order = names[turn:] + names[:turn]
        order = order if repetition % 2 else order[::-1]
        for place, clients, batch, share in FIXED:
            rate = int(capacity[place, clients, batch] * share)
            for name in order:
                row = g.measure(client, servers[name], places[place], clients, batch, rate, total=total(batch) // (2 if batch == 1 else 1))
                print(json.dumps(dict(kind="fixed", server=name, place=place, clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)), flush=True)
        for place, clients, batch in FREE:
            for name in order:
                row = g.measure(client, servers[name], places[place], clients, batch, 0, total=65536 if batch == 1 else 196608)
                print(json.dumps(dict(kind="free", server=name, place=place, clients=clients, batch=batch, repetition=repetition, **row)), flush=True)


main()

"""Which way to accept connections keeps the tail low? One Fang binary with switches, and Axum."""
import json, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

FIXED = [("one", 1024, 0.5), ("one", 1024, 0.65), ("one", 1024, 0.8), ("one", 1024, 0.9), ("one", 256, 0.8), ("one", 64, 0.8),
         ("split", 64, 0.8), ("split", 256, 0.8), ("split", 1024, 0.8), ("shared", 64, 0.8), ("shared", 256, 0.8), ("shared", 1024, 0.8)]
# place, clients, requests per connection
FREE = [("shared", 64, 64), ("shared", 1024, 64), ("one", 1024, 64), ("split", 256, 64), ("shared", 64, 1), ("shared", 1024, 1), ("one", 256, 1)]


def main():
    client, fang, axum, repetitions = *sys.argv[1:4], int(sys.argv[4])
    places = g.layouts()
    servers = {"base": fang, "same": fang, "one": fang + " --accept=1", "turn": fang + " --accept=2", "batch": fang + " --accept=3",
               "first": fang + " --accept=4", "bulk": fang + " --accept=5", "axum": axum}
    names, capacity = list(servers), {}
    for place, clients in dict.fromkeys((place, clients) for place, clients, _ in FIXED):
        found = {name: statistics.median(g.measure(client, servers[name], places[place], clients, 64, 0, total=131072)["rps"] for _ in range(3))
                 for name in ("base", "axum")}
        capacity[place, clients] = min(found.values())
        print(json.dumps(dict(kind="capacity", place=place, clients=clients, **found)), flush=True)
    for repetition in range(repetitions):
        turn = repetition * 3 % len(names)
        order = names[turn:] + names[:turn]
        order = order if repetition % 2 else order[::-1]
        for place, clients, share in FIXED:
            rate = int(capacity[place, clients] * share)
            for name in order:
                row = g.measure(client, servers[name], places[place], clients, 64, rate, total=131072)
                print(json.dumps(dict(kind="fixed", server=name, place=place, clients=clients, share=share, rate=rate, repetition=repetition, **row)), flush=True)
        for place, clients, batch in FREE:
            for name in order:
                row = g.measure(client, servers[name], places[place], clients, batch, 0, total=65536 if batch == 1 else 196608)
                print(json.dumps(dict(kind="free", server=name, place=place, clients=clients, batch=batch, repetition=repetition, **row)), flush=True)


main()

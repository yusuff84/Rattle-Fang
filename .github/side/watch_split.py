"""How should the workers of a server with two or more CPUs share the wait for reports? Diagnostic variants and Axum."""
import json, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# place, clients, requests per connection, share of the capacity of the slower server
FIXED = [("split", 64, 64, 0.5), ("split", 64, 64, 0.8), ("split", 256, 64, 0.8), ("split", 1024, 64, 0.8), ("split", 64, 1, 0.6),
         ("shared", 64, 64, 0.8), ("shared", 1024, 64, 0.8), ("shared", 64, 1, 0.6)]
FREE = [("split", 64, 64), ("split", 256, 1), ("shared", 256, 64), ("shared", 256, 1)]


def main():
    binaries, repetitions = Path(sys.argv[1]), int(sys.argv[2])
    client, fang = str(binaries / "client"), str(binaries / "watch")
    places, capacity = g.layouts(), {}
    # "same" is "due" once more: with several CPUs the workers do not accept.
    servers = {"due": str(binaries / "due"), "same": fang, "eight": f"{fang} --watch=1", "alone": f"{fang} --watch=2", "pair": f"{fang} --watch=4",
               "axum": str(binaries / "axum")}
    names = list(servers)
    for place, clients, batch in dict.fromkeys(cell[:3] for cell in FIXED):
        found = {name: statistics.median(g.measure(client, servers[name], places[place], clients, batch, 0, total=65536 if batch == 1 else 196608)["rps"] for _ in range(3))
                 for name in ("due", "axum")}
        capacity[place, clients, batch] = min(found.values())
        print(json.dumps(dict(kind="capacity", place=place, clients=clients, batch=batch, **found)), flush=True)
    for repetition in range(repetitions):
        turn = repetition * 5 % len(names)
        order = names[turn:] + names[:turn]
        order = order if repetition % 2 else order[::-1]
        for place, clients, batch, share in FIXED:
            rate = int(capacity[place, clients, batch] * share)
            for name in order:
                row = g.measure(client, servers[name], places[place], clients, batch, rate, total=65536 if batch == 1 else 262144)
                print(json.dumps(dict(kind="fixed", server=name, place=place, clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)), flush=True)
        for place, clients, batch in FREE:
            for name in order:
                row = g.measure(client, servers[name], places[place], clients, batch, 0, total=65536 if batch == 1 else 262144)
                print(json.dumps(dict(kind="free", server=name, place=place, clients=clients, batch=batch, repetition=repetition, **row)), flush=True)


main()

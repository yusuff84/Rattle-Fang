"""How should the workers of a server with one CPU share the wait for reports? Diagnostic variants and Axum."""
import json, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per connection, requests per second or share of the capacity of the slower server
FIXED = [(1024, 64, 13500), (1024, 64, 17500), (1024, 64, 24000), (1024, 64, 0.5), (1024, 64, 0.65), (256, 64, 17500), (64, 64, 17500), (256, 1, 0.6)]
FREE = [(256, 1), (1024, 64)]


def main():
    binaries, repetitions = Path(sys.argv[1]), int(sys.argv[2])
    client, fang = str(binaries / "client"), str(binaries / "watch")
    place, names, capacity = g.layouts()["one"], [], {}
    servers = {"due": str(binaries / "due"), "accept": fang, "eight": f"{fang} --watch=1", "alone": f"{fang} --watch=2", "pair": f"{fang} --watch=4",
               "batch": f"chrt -b 0 {fang}", "axum": str(binaries / "axum")}
    names = list(servers)
    for clients, batch in ((1024, 64), (256, 1)):
        found = {name: statistics.median(g.measure(client, servers[name], place, clients, batch, 0, total=65536 if batch == 1 else 131072)["rps"] for _ in range(3))
                 for name in ("due", "axum")}
        capacity[clients, batch] = min(found.values())
        print(json.dumps(dict(kind="capacity", place="one", clients=clients, batch=batch, **found)), flush=True)
    for repetition in range(repetitions):
        turn = repetition * 3 % len(names)
        order = names[turn:] + names[:turn]
        order = order if repetition % 2 else order[::-1]
        for clients, batch, share in FIXED:
            rate = share if share > 1 else int(capacity[clients, batch] * share)
            for name in order:
                row = g.measure(client, servers[name], place, clients, batch, rate, total=32768 if batch == 1 else 131072)
                print(json.dumps(dict(kind="fixed", server=name, place="one", clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)), flush=True)
        for clients, batch in FREE:
            for name in order:
                row = g.measure(client, servers[name], place, clients, batch, 0, total=65536 if batch == 1 else 196608)
                print(json.dumps(dict(kind="free", server=name, place="one", clients=clients, batch=batch, repetition=repetition, **row)), flush=True)


main()

"""Paired comparison of the exact base and head, with a second copy of the base."""
import json, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g


def main():
    client, servers = sys.argv[1], dict(item.split("=", 1) for item in sys.argv[2:])
    places, names = g.layouts(), ["base", "same", "head", "axum"]
    cells = [(place, clients, rate) for place in ("one", "shared", "split") for clients in (256, 1024)
             for rate in ((14000, 24000, 40000) if place == "one" else (14000, 24000))]
    # The counting builds only count. Their latency is not used.
    for place, clients, rate in cells:
        for name in ("base-count", "head-count"):
            began = time.monotonic()
            row = g.measure(client, servers[name], places[place], clients, 64, rate, total=131072, keep=True)
            print(json.dumps(dict(kind="count", server=name, place=place, clients=clients, rate=rate, seconds=time.monotonic() - began,
                                  errors=row["errors"], output=row["output"])), flush=True)
    for repetition in range(8):
        order = names[repetition % 4:] + names[:repetition % 4]
        for place, clients, rate in cells:
            for name in order if repetition % 2 else order[::-1]:
                row = g.measure(client, servers[name], places[place], clients, 64, rate, total=131072)
                print(json.dumps(dict(kind="paired", server=name, place=place, clients=clients, rate=rate, repetition=repetition, **row)), flush=True)


main()

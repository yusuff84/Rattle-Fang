"""One cell: 256 clients with one request per connection at 60% of the capacity. Two copies of master against two copies of the change.
Arguments: binaries, rounds, number of this runner."""
import json, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

CLIENTS, SHARE, NAMES = 256, 0.6, ["base", "same", "head", "twin"]


def main():
    binaries, rounds, runner = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    client, place = f"{binaries}/client", g.layouts()["one"]
    # As before: the slower of master and Axum sets the rate.
    found = {name: statistics.median(g.measure(client, f"{binaries}/{name}", place, CLIENTS, 1, 0, total=65536)["rps"] for _ in range(3))
             for name in ("base", "axum")}
    rate = int(min(found.values()) * SHARE)
    print(json.dumps(dict(kind="capacity", place="one", clients=CLIENTS, batch=1, **found)), flush=True)
    for repetition in range(rounds):
        for name in g.balanced(NAMES, runner * rounds + repetition):
            row = g.measure(client, f"{binaries}/{name}", place, CLIENTS, 1, rate, total=98304)
            print(json.dumps(dict(kind="fixed", server=name, place="one", clients=CLIENTS, batch=1, share=SHARE, rate=rate, repetition=repetition, **row)), flush=True)


main()

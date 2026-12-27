"""What the notes of the workers cost. n0 is the first version. n1, n2 and n3 make them cheaper one step at a time. Arguments: binaries, repetitions."""
import json, os, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g


def precise(pid):
    """CPU seconds of all threads. The server neither starts nor ends a thread during a run."""
    total = 0
    for task in os.listdir(f"/proc/{pid}/task"):
        with open(f"/proc/{pid}/task/{task}/schedstat") as stat:
            total += int(stat.read().split()[0])
    return total / 1e9


g.cpu_seconds = precise
STEPS = ["n0", "n1", "n2", "n3"]
# placement, clients, requests per connection, share of the capacity, requests
CELLS = [("shared", 256, 64, 0, 524288), ("shared", 64, 64, 0.8, 196608), ("shared", 1024, 64, 0.8, 196608), ("shared", 64, 1, 0.6, 32768),
         ("split", 64, 64, 0, 196608), ("split", 64, 64, 0.8, 196608), ("one", 1024, 64, 0, 196608)]


def turned(names, repetition):
    turn = repetition % len(names)
    order = names[turn:] + names[:turn]
    return order if repetition % 2 else order[::-1]


def main():
    binaries, repetitions = sys.argv[1], int(sys.argv[2])
    client, places, capacity = f"{binaries}/client", g.layouts(), {}
    for place, clients, batch, share, _ in CELLS:
        if share:
            capacity[place, clients, batch] = statistics.median(g.measure(client, f"{binaries}/due", places[place], clients, batch, 0,
                                                                          total=65536 if batch == 1 else 131072)["rps"] for _ in range(3))
            print(json.dumps({"kind": "capacity", "place": place, "clients": clients, "batch": batch, "due": capacity[place, clients, batch]}), flush=True)
    for repetition in range(repetitions):
        for place, clients, batch, share, total in CELLS:
            names = ["accept" if place == "one" else "copy", "due", *STEPS]
            rate = int(capacity[place, clients, batch] * share) if share else 0
            for name in turned(names, repetition):
                row = g.measure(client, f"{binaries}/{name}", places[place], clients, batch, rate, total=total)
                print(json.dumps({"kind": "fixed" if share else "free", "server": name, "place": place, "clients": clients, "batch": batch,
                                  **({"share": share, "rate": rate} if share else {}), "repetition": repetition, **row}), flush=True)


main()

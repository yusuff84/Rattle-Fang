"""A server with three CPUs and a client with one. Handlers that are fast, and some that compute almost as long as a fast one may. Arguments: binaries, repetitions, number of this runner."""
import json, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

NAMES = ["due", "copy", "single", "pace"]
# Microseconds that every handler computes, and clients. The limit of a fast handler is 20 us.
CASES = [(0, 64), (0, 1024), (8, 64), (15, 64), (19, 256)]


def main():
    binaries, repetitions, runner = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    client, place = f"{binaries}/client", g.layouts()["one"][::-1]
    print(json.dumps(dict(kind="place", server=place[0], client=place[1])), flush=True)
    for spin, clients in CASES:
        commands = {name: f"{binaries}/{name}" + (f" --spin-us={spin}" if spin else "") for name in NAMES}
        capacity = statistics.median(g.measure(client, commands["due"], place, clients, 64, 0, total=131072)["rps"] for _ in range(3))
        for repetition in range(repetitions):
            for cell, share in enumerate((0.3, 0.6, 0.85, 0)):
                for name in g.balanced(NAMES, runner * repetitions + repetition + cell):
                    row = g.measure(client, commands[name], place, clients, 64, int(capacity * share), total=131072)
                    print(json.dumps(dict(kind="fixed" if share else "free", server=name, place=f"three-spin{spin}", clients=clients, batch=64,
                                          share=share, rate=int(capacity * share), repetition=repetition, **row)), flush=True)


main()

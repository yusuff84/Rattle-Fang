"""Handlers that compute: just below and above the limit of a fast handler, and long ones now and then. Arguments: binaries, repetitions, number of this runner."""
import json, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

NAMES = ["due", "copy", "single", "pace"]
# Microseconds of a handler, and every how many requests it takes them.
CASES = [(15, 1), (50, 1), (100, 20), (1000, 500)]


def main():
    binaries, repetitions, runner = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    client, places = f"{binaries}/client", g.layouts()
    for place_name in ("split", "shared", "one"):
        for spin, every in CASES:
            commands = {name: f"{binaries}/{name} --spin-us={spin} --spin-every={every}" for name in NAMES}
            capacity = statistics.median(g.measure(client, commands["due"], places[place_name], 64, 64, 0, total=65536)["rps"] for _ in range(3))
            for repetition in range(repetitions):
                for cell, share in enumerate((0.4, 0.7, 0)):
                    for name in g.balanced(NAMES, runner * repetitions + repetition + cell):
                        row = g.measure(client, commands[name], places[place_name], 64, 64, int(capacity * share), total=65536)
                        print(json.dumps(dict(kind="fixed" if share else "free", server=name, place=f"{place_name}-spin{spin}/{every}", clients=64, batch=64,
                                              share=share, rate=int(capacity * share), repetition=repetition, **row)), flush=True)


main()

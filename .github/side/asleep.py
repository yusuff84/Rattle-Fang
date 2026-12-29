"""The same handler is fast, but now and then it sleeps, like one that reads something that is not in its cache. Arguments: binaries, repetitions, number of this runner."""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# Placement, requests per second, microseconds of sleep, and every how many requests the handler sleeps.
CASES = [("split", 24000, 200, 500), ("split", 24000, 1000, 1000), ("split", 24000, 1000, 10000), ("one", 12000, 1000, 1000), ("one", 12000, 1000, 10000)]


def main():
    binaries, repetitions, runner = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    client, places = f"{binaries}/client", g.layouts()
    for repetition in range(repetitions):
        for cell, (place, rate, micros, every) in enumerate(CASES):
            for name in g.balanced(g.arms(place), runner * repetitions + repetition + cell):
                row = g.measure(client, f"{binaries}/{name} --sleep --spin-us={micros} --spin-every={every}", places[place], 256, 64, rate, total=rate * 8 // 256 * 256)
                print(json.dumps(dict(kind="fixed", server=name, place=f"{place}-sleep{micros}/{every}", clients=256, batch=64, share=rate, rate=rate, repetition=repetition, **row)), flush=True)


main()

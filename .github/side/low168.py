"""Low loads, where the server rests most of the time. The rates do not depend on the machine. Arguments: binaries, repetitions, number of this runner."""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per second
LOW = {"one": [(256, 12000), (1024, 13500), (256, 20000), (256, 30000)], "split": [(16, 12000), (64, 24000), (256, 40000)]}


def main():
    binaries, repetitions, runner = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    places = g.layouts()
    for repetition in range(repetitions):
        for name, loads in LOW.items():
            for cell, (clients, rate) in enumerate(loads):
                for server in g.balanced(g.arms(name, True), runner * repetitions + repetition + cell):
                    row = g.measure(f"{binaries}/client", f"{binaries}/{server}", places[name], clients, 64, rate, total=min(rate * 8, 4096 * clients) // clients * clients)
                    print(json.dumps(dict(kind="fixed", server=server, place=f"{name}-low", clients=clients, batch=64, share=rate, rate=rate, repetition=repetition, **row)), flush=True)


main()

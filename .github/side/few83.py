"""Few clients at fixed rates, with the first and the later requests of a connection apart. Arguments: directory with the binaries, repetitions, number of this runner, servers."""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per connection, requests per second of all clients together
CELLS = [(16, 64, 24000), (16, 64, 12000), (16, 16, 24000), (256, 64, 16000)]


def main():
    binaries, repetitions, runner, names = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4:]
    place = g.layouts()["split"]
    for repetition in range(repetitions):
        for cell, (clients, batch, rate) in enumerate(CELLS):
            for name in g.balanced(names, runner * repetitions + repetition + cell):
                row = g.measure(f"{binaries}/client", f"{binaries}/{name}", place, clients, batch, rate, total=min(131072, clients * 4096))
                print(json.dumps(dict(kind="fixed", server=name, place="split-few", clients=clients, batch=batch, share=rate, rate=rate, repetition=repetition, **row)), flush=True)


main()

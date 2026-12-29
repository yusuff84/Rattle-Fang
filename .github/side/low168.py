"""Low loads, where the server rests most of the time, and short connections at low rates. The rates do not depend on the machine.
Arguments: binaries, one, two or three (the CPUs of the server), repetitions, number of this runner."""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per connection, requests per second
LOADS = {"one": {"one-low": [(256, 64, 12000), (1024, 64, 13500), (256, 64, 20000), (256, 64, 30000)], "one-short": [(64, 1, 2000), (64, 1, 6000)]},
         "two": {"split-low": [(16, 64, 12000), (64, 64, 24000), (256, 64, 40000)], "split-short": [(64, 1, 2000), (64, 1, 6000), (64, 1, 10000), (64, 8, 16000)]},
         "three": {"three-low": [(16, 64, 16000), (64, 64, 14000), (64, 64, 20000), (64, 64, 28000), (256, 64, 22000)], "three-short": [(64, 1, 2000), (64, 1, 6000), (64, 8, 18000)]}}


def main():
    binaries, cpus, repetitions, runner = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
    places = g.layouts()
    # Three CPUs for the server and one for the client.
    client, server = places["one"]
    places["three"] = (server, client)
    for repetition in range(repetitions):
        for name, loads in LOADS[cpus].items():
            for cell, (clients, batch, rate) in enumerate(loads):
                # Whole connections, and at most 4,096 requests for each client.
                total = min(rate * (8 if cpus == "one" else 6), 4096 * clients) // (clients * batch) * clients * batch
                for kind in g.balanced(g.arms(name, True), runner * repetitions + repetition + cell):
                    row = g.measure(f"{binaries}/client", f"{binaries}/{kind}", places[name.split("-")[0]], clients, batch, rate, total=total)
                    print(json.dumps(dict(kind="fixed", server=kind, place=name, clients=clients, batch=batch, share=rate, rate=rate, repetition=repetition, **row)), flush=True)


main()

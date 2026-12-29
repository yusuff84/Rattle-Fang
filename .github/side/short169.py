"""Short connections and moderate loads at which the workers may still call in advance, on one, two and three server CPUs. The builds t20 and t100 differ only in the number of
overlaps from which on they call on demand. Arguments: binaries, place, repetitions, number of this runner."""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per connection, requests per second
LOADS = {"one": [(64, 1, 2000), (64, 1, 5000), (64, 1, 10000), (256, 1, 14000), (64, 8, 12000)],
         "split": [(64, 1, 2000), (64, 1, 5000), (64, 1, 9000), (64, 1, 14000), (256, 1, 9000), (64, 8, 16000), (64, 64, 32000)],
         "three": [(64, 1, 2000), (64, 1, 6000), (64, 8, 12000), (64, 64, 16000), (64, 64, 28000)]}
SERVERS = ["base", "due", "copy", "t20", "t100", "axum"]


def main():
    binaries, name, repetitions, runner = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
    found = g.layouts()
    # Three CPUs for the server and one for the client.
    client, server = found["one"]
    found["three"] = (server, client)
    place = found[name]
    for repetition in range(repetitions):
        for cell, (clients, batch, rate) in enumerate(LOADS[name]):
            for kind in g.balanced(SERVERS, runner * repetitions + repetition + cell):
                total = rate * 4 // (clients * batch) * clients * batch
                row = g.measure(f"{binaries}/client", f"{binaries}/{kind}", place, clients, batch, rate, total=total, keep=True)
                seen = [line.split()[1:] for line in row.pop("output", "").splitlines() if line.startswith("pace ")]
                row.pop("sent", None)
                if seen:
                    row["pace"] = [int(value) for value in seen[-1]]
                print(json.dumps(dict(kind="fixed", server=kind, place=f"{name}-short", clients=clients, batch=batch, share=rate, rate=rate, repetition=repetition, **row)), flush=True)


main()

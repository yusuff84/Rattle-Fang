"""How many overlaps in ten milliseconds should let the workers call on demand with three server CPUs? The builds t20, t40, t60 and t100 differ only in this number.
Arguments: binaries, repetitions, number of this runner."""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per connection, requests per second
LOADS = [(64, 64, 10000), (64, 64, 14000), (64, 64, 18000), (64, 64, 22000), (64, 64, 28000), (16, 64, 16000), (256, 64, 22000), (64, 8, 18000), (64, 1, 9000)]
SERVERS = ["due", "copy", "t20", "t40", "t60", "t100"]


def main():
    binaries, repetitions, runner = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    # Three CPUs for the server and one for the client.
    client, server = g.layouts()["one"]
    for repetition in range(repetitions):
        for cell, (clients, batch, rate) in enumerate(LOADS):
            # Whole connections, and at most 4,096 requests for each client.
            total = min(rate * 4, 4096 * clients) // (clients * batch) * clients * batch
            for kind in g.balanced(SERVERS, runner * repetitions + repetition + cell):
                row = g.measure(f"{binaries}/client", f"{binaries}/{kind}", (server, client), clients, batch, rate, total=total, keep=True)
                seen = [line.split()[1:] for line in row.pop("output", "").splitlines() if line.startswith("pace ")]
                row.pop("sent", None)
                if seen:
                    row["pace"] = [int(value) for value in seen[-1]]
                print(json.dumps(dict(kind="fixed", server=kind, place="three-low", clients=clients, batch=batch, share=rate, rate=rate, repetition=repetition, **row)), flush=True)


main()

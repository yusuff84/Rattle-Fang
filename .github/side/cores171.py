"""The same thresholds when the two CPUs of the server belong to two cores. The client runs on the other CPU of each core.
Arguments: binaries, repetitions, number of this runner."""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per connection, requests per second
LOADS = [(64, 64, 10000), (64, 64, 14000), (64, 64, 18000), (64, 64, 24000), (64, 64, 32000), (16, 64, 16000), (256, 64, 40000), (64, 8, 16000), (64, 1, 9000)]
SERVERS = ["due", "copy", "t20", "t40", "t60", "t100"]


def main():
    binaries, repetitions, runner = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    server, client = (",".join(part) for part in zip(*(sorted(cpus.split(","), key=int) for cpus in g.layouts()["split"])))
    print(json.dumps({"server": server, "client": client}), flush=True)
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
                print(json.dumps(dict(kind="fixed", server=kind, place="cores-low", clients=clients, batch=batch, share=rate, rate=rate, repetition=repetition, **row)), flush=True)


main()

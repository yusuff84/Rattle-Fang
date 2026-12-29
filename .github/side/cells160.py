"""The slowest requests of a server with one CPU at low loads: three limits for the start of calls on demand, the first part alone, pull request 552 twice, and Axum.
Arguments: test servers, repetitions, number of this runner."""
import json, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

SECONDS = 8
SERVERS = ["due", "copy", "single", "now", "high", "steady"]
# Clients, requests per second, and whether another client asks for a large response three times per second.
CASES = [(256, 12000, False), (1024, 13500, False), (256, 20000, False), (256, 12000, True)]


def large(program, cpus):
    def start(port):
        process = subprocess.Popen(["taskset", "-c", cpus, program, str(port), "large", "0", "3"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

        def end():
            process.communicate(timeout=30)
            assert process.returncode == 0, process.returncode
        return end
    return start


def main():
    folder, repetitions, runner = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    place = g.layouts()["one"]
    for repetition in range(repetitions):
        for cell, (clients, rate, is_large) in enumerate(CASES):
            # The test server of Axum has no large response.
            for server in g.balanced(SERVERS if is_large else [*SERVERS, "axum"], runner * repetitions + repetition + cell):
                row = g.measure(f"{folder}/client", f"{folder}/{server}{' --large' if is_large else ''}", place, clients, 64, rate, total=rate * SECONDS // clients * clients,
                                watch=large(f"{folder}/peer", place[1]) if is_large else None, keep=True)
                output = row.pop("output", "")
                row.pop("trace", None)
                row.pop("sent", None)
                # Time that the pool has seen, time on demand, surprises, yields in advance and on demand, and how often calls on demand have begun.
                seen = [line.split()[1:] for line in output.splitlines() if line.startswith("pace ")]
                if seen:
                    row["pace"] = [int(value) for value in seen[-1]]
                print(json.dumps(dict(kind="fixed", server=server, place="one-large-3" if is_large else "one-plain", clients=clients, batch=64, share=rate, rate=rate,
                                      repetition=repetition, **row)), flush=True)


main()

"""Clients that delay a worker, next to requests that do not. Arguments: binaries, repetitions, number of this runner."""
import json, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

NAMES = ["due", "copy", "single", "pace"]
# What the other client does, for how many microseconds it waits, and its requests per second. After a delay the workers
# call in advance for 256 times as long, so three times a second is rare enough to find them calling on demand.
CASES = [("late", 100, 500), ("late", 1000, 3), ("large", 0, 100), ("large", 0, 3)]
RATES = {"one": 12000, "split": 24000}


def peer(program, cpus, case):
    def start(port):
        process = subprocess.Popen(["taskset", "-c", cpus, program, str(port), *map(str, case)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

        def end():
            out, _ = process.communicate(timeout=30)
            assert process.returncode == 0, process.returncode
            return int(out)
        return end
    return start


def main():
    binaries, repetitions, runner = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    client, places = f"{binaries}/client", g.layouts()
    for repetition in range(repetitions):
        for place, rate in RATES.items():
            for cell, case in enumerate(CASES):
                for name in g.balanced(NAMES, runner * repetitions + repetition + cell):
                    row = g.measure(client, f"{binaries}/{name} --large", places[place], 256, 64, rate, total=rate * 8 // 256 * 256,
                                    watch=peer(f"{binaries}/peer", places[place][1], case))
                    row["peer_requests"] = row.pop("trace")
                    assert row["peer_requests"] >= 0.8 * 8 * case[2], row
                    print(json.dumps(dict(kind="fixed", server=name, place=f"{place}-{case[0]}{case[1] or ''}-{case[2]}", clients=256, batch=64, share=rate, rate=rate,
                                          repetition=repetition, **row)), flush=True)


main()

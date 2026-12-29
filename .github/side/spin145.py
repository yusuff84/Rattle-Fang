"""Handlers that compute, on one CPU, with the time slices that Linux gives threads on machines with one and two CPUs and on this one. Arguments: binaries, repetitions, number of this runner."""
import json, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

NAMES = ["due", "single", "pace", "late7", "fair"]
SLICE = "/sys/kernel/debug/sched/base_slice_ns"
# Microseconds of a handler, whether another program that never sleeps shares the CPU, share of the capacity or 0 for no limit
CELLS = [(30, False, 0.7), (30, False, 0), (110, False, 0.7), (110, False, 0), (300, False, 0.7), (300, False, 0), (30, True, 0.8), (110, True, 0.8), (30, True, 0), (110, True, 0)]
SECONDS = 2.5


def say(**row):
    print(json.dumps(row), flush=True)


def neighbor(cpu):
    def start(_):
        process = subprocess.Popen(["taskset", "-c", cpu, "sh", "-c", "while :; do :; done"])

        def end():
            process.kill()
            process.wait()
        return end
    return start


def main():
    binaries, repetitions, runner = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    client, place = f"{binaries}/client", g.layouts()["one"]
    usual = int(subprocess.run(["sudo", "cat", SLICE], stdout=subprocess.PIPE, check=True).stdout)
    say(kind="slice", usual=usual)
    watch = neighbor(place[0])
    slices = dict.fromkeys([700_000, 1_400_000, usual])
    for number, slice_ns in enumerate(slices):
        subprocess.run(["sudo", "tee", SLICE], input=str(slice_ns).encode(), stdout=subprocess.DEVNULL, check=True)
        now = int(subprocess.run(["sudo", "cat", SLICE], stdout=subprocess.PIPE, check=True).stdout)
        assert now == slice_ns, (now, slice_ns)
        capacity = {}
        for spin, is_near in dict.fromkeys(cell[:2] for cell in CELLS):
            guess = 64 * max(64, int(1e6 / (spin + 12) / (2 if is_near else 1) * 1.5 / 64))
            rates = [g.measure(client, f"{binaries}/due --spin-us={spin} --spin-every=1", place, 64, 64, 0, total=guess, watch=watch if is_near else None)["rps"] for _ in range(3)]
            capacity[spin, is_near] = statistics.median(rates)
            say(kind="capacity", slice=slice_ns, spin=spin, near=is_near, rps=capacity[spin, is_near])
        for repetition in range(repetitions):
            for cell, (spin, is_near, share) in enumerate(CELLS):
                rate = int(capacity[spin, is_near] * share)
                total = 64 * max(64, int((rate or capacity[spin, is_near]) * SECONDS / 64))
                for name in g.balanced(NAMES, runner * repetitions * len(slices) + number * repetitions + repetition + cell):
                    row = g.measure(client, f"{binaries}/{name} --spin-us={spin} --spin-every=1", place, 64, 64, rate, total=total, watch=watch if is_near else None)
                    row.pop("trace", None)
                    say(kind="fixed" if share else "free", server=name, place=f"spin{spin}-{'near' if is_near else 'alone'}-{slice_ns / 1e6:.1f}", clients=64, batch=64,
                        share=share, rate=rate, repetition=repetition, **row)


main()

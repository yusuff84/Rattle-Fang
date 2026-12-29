"""How long may a worker work without a break before it yields, for each time slice that Linux gives threads on machines with 1, 2, 4 and at least 8 CPUs?
Arguments: binaries, echo servers, part, repetitions, number of this runner."""
import json, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

SLICE = "/sys/kernel/debug/sched/base_slice_ns"
SLICES = [700_000, 1_400_000, 2_100_000, 2_800_000]
LIMITS = ["pace", "awake1", "awake2", "awake4", "late7"]
ARMS = {"one": ["due", "single", *LIMITS, "axum"], "two": ["due", *LIMITS, "axum"], "spin": LIMITS}
# clients, requests per connection, share of the capacity of the slower of master and Axum, or 0 for no limit
CELLS = {"one": [(64, 64, 0.7), (64, 64, 0.85), (1024, 64, 0.85), (64, 64, 0)],
         "two": [(64, 64, 0.4), (64, 64, 0.7), (1024, 64, 0.7), (64, 64, 0)]}
# Microseconds of a handler, whether another program that never sleeps shares the CPU, share of the capacity or 0 for no limit
SPINS = [(30, False, 0.7), (30, False, 0), (110, False, 0.7), (110, False, 0), (300, False, 0.7), (300, False, 0), (30, True, 0.8), (110, True, 0.8)]
SECONDS = 2.5


def say(**row):
    print(json.dumps(row), flush=True)


def neighbor(cpus):
    """On every CPU of the server another program that never sleeps."""
    def start(_):
        processes = [subprocess.Popen(["taskset", "-c", cpu, "sh", "-c", "while :; do :; done"]) for cpu in cpus.split(",")]

        def end():
            for process in processes:
                process.kill()
                process.wait()
        return end
    return start


def set_slice(slice_ns):
    subprocess.run(["sudo", "tee", SLICE], input=str(slice_ns).encode(), stdout=subprocess.DEVNULL, check=True)
    now = int(subprocess.run(["sudo", "cat", SLICE], stdout=subprocess.PIPE, check=True).stdout)
    assert now == slice_ns, (now, slice_ns)


def near(part, binaries, repetitions, runner):
    found = g.layouts()
    place = {"one": found["one"], "two": found["split"]}[part]
    client, names, watch = f"{binaries}/client", ARMS[part], neighbor(place[0])
    for number, slice_ns in enumerate(SLICES):
        set_slice(slice_ns)
        capacity = {}
        for clients, batch in dict.fromkeys(cell[:2] for cell in CELLS[part]):
            rates = {name: statistics.median(g.measure(client, f"{binaries}/{name}", place, clients, batch, 0, total=65536, watch=watch)["rps"] for _ in range(3))
                     for name in ("due", "axum")}
            capacity[clients, batch] = min(rates.values())
            say(kind="capacity", place=f"near{part}-{slice_ns / 1e6:.1f}", clients=clients, batch=batch, **rates)
        for repetition in range(repetitions):
            for cell, (clients, batch, share) in enumerate(CELLS[part]):
                rate = int(capacity[clients, batch] * share)
                for name in g.balanced(names, runner * repetitions * len(SLICES) + number * repetitions + repetition + cell):
                    row = g.measure(client, f"{binaries}/{name}", place, clients, batch, rate, total=65536, watch=watch)
                    row.pop("trace", None)
                    say(kind="fixed" if share else "free", server=name, place=f"near{part}-{slice_ns / 1e6:.1f}", clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)


def spin(binaries, echoes, repetitions, runner):
    client, place = f"{binaries}/client", g.layouts()["one"]
    watch = neighbor(place[0])
    for number, slice_ns in enumerate(SLICES):
        set_slice(slice_ns)
        capacity = {}
        for spin, is_near in dict.fromkeys(cell[:2] for cell in SPINS):
            guess = 64 * max(64, int(1e6 / (spin + 12) / (2 if is_near else 1) * 1.5 / 64))
            rates = [g.measure(client, f"{echoes}/pace --spin-us={spin} --spin-every=1", place, 64, 64, 0, total=guess, watch=watch if is_near else None)["rps"] for _ in range(3)]
            capacity[spin, is_near] = statistics.median(rates)
            say(kind="capacity", slice=slice_ns, spin=spin, near=is_near, rps=capacity[spin, is_near])
        for repetition in range(repetitions):
            for cell, (spin, is_near, share) in enumerate(SPINS):
                rate = int(capacity[spin, is_near] * share)
                total = 64 * max(64, int((rate or capacity[spin, is_near]) * SECONDS / 64))
                for name in g.balanced(ARMS["spin"], runner * repetitions * len(SLICES) + number * repetitions + repetition + cell):
                    row = g.measure(client, f"{echoes}/{name} --spin-us={spin} --spin-every=1", place, 64, 64, rate, total=total, watch=watch if is_near else None)
                    row.pop("trace", None)
                    say(kind="fixed" if share else "free", server=name, place=f"spin{spin}-{'near' if is_near else 'alone'}-{slice_ns / 1e6:.1f}", clients=64, batch=64,
                        share=share, rate=rate, repetition=repetition, **row)


binaries, echoes, part, repetitions, runner = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
if part == "spin":
    spin(binaries, echoes, repetitions, runner)
else:
    near(part, binaries, repetitions, runner)

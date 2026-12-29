"""Both parts as on machines with 1, 2 and 4 CPUs and an older kernel: Linux gives threads the time slice of such a machine, and the list of its
CPUs names as many. The server runs on one or two CPUs, alone or next to a program that never sleeps. Arguments: binaries, echo servers, part, repetitions,
number of this runner."""
import json, statistics, subprocess, sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

SCHED = Path("/sys/kernel/debug/sched")
# The values of a machine with one CPU. Linux multiplies them by 1 + log2(CPUs). Before Linux 6.6 there are three.
KNOBS = {name: value for name, value in {"base_slice_ns": 750_000, "min_granularity_ns": 750_000, "latency_ns": 6_000_000,
                                         "wakeup_granularity_ns": 1_000_000}.items() if (SCHED / name).exists()}
ONLINE = Path("/sys/devices/system/cpu/online")
MACHINES = {4: (3, "0-3"), 1: (1, "0"), 2: (2, "0-1")}
ARMS = {"one": ["base", "due", "single", "pace", "axum"], "two": ["base", "due", "pace", "axum"], "spin": ["due", "single", "pace"]}
# clients, requests per connection, whether another program that never sleeps shares the CPUs, share of the capacity of the slower of master and
# Axum, or 0 for no limit
CELLS = {"one": [(64, 64, False, 0.5), (1024, 64, False, 0.8), (256, 1, False, 0.6), (64, 64, False, 0),
                 (64, 64, True, 0.7), (64, 64, True, 0.85), (1024, 64, True, 0.85), (64, 64, True, 0)],
         "two": [(64, 64, False, 0.5), (1024, 64, False, 0.8), (256, 1, False, 0.6), (64, 64, False, 0),
                 (64, 64, True, 0.4), (64, 64, True, 0.7), (1024, 64, True, 0.7), (64, 64, True, 0)]}
# Microseconds of a handler, whether that program shares the CPU, share of the capacity or 0 for no limit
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


def become(cpus, listed):
    """From now on programs find a machine with so many CPUs."""
    factor, online = MACHINES[cpus]
    wanted = {name: value * factor for name, value in KNOBS.items()}
    if cpus == 4:
        say(kind="slices", found={name: int((SCHED / name).read_text()) for name in KNOBS}, wanted=wanted)
    for name, value in wanted.items():
        (SCHED / name).write_text(str(value))
    listed.write_text(online + "\n")
    now = {name: int((SCHED / name).read_text()) for name in KNOBS}
    assert KNOBS and (now, ONLINE.read_text()) == (wanted, online + "\n"), (now, ONLINE.read_text())


def near(part, binaries, repetitions, runner, place, listed):
    client, names = f"{binaries}/client", ARMS[part]
    # The server cannot use more CPUs than the machine has.
    for number, cpus in enumerate(cpus for cpus in MACHINES if cpus >= len(place[0].split(","))):
        become(cpus, listed)
        capacity = {}
        for load in dict.fromkeys(cell[:3] for cell in CELLS[part]):
            clients, batch, is_near = load
            rates = {name: statistics.median(g.measure(client, f"{binaries}/{name}", place, clients, batch, 0, total=65536, watch=neighbor(place[0]) if is_near else None)["rps"]
                                             for _ in range(3)) for name in ("base", "axum")}
            capacity[load] = min(rates.values())
            say(kind="capacity", place=f"m{cpus}-{'near' if is_near else ''}{part}", clients=clients, batch=batch, **rates)
        for repetition in range(repetitions):
            for cell, (clients, batch, is_near, share) in enumerate(CELLS[part]):
                rate = int(capacity[clients, batch, is_near] * share)
                for name in g.balanced(names, runner * repetitions * len(MACHINES) + number * repetitions + repetition + cell):
                    row = g.measure(client, f"{binaries}/{name}", place, clients, batch, rate, total=65536, watch=neighbor(place[0]) if is_near else None)
                    row.pop("trace", None)
                    say(kind="fixed" if share else "free", server=name, place=f"m{cpus}-{'near' if is_near else ''}{part}", clients=clients, batch=batch, share=share,
                        rate=rate, repetition=repetition, **row)


def spin(binaries, echoes, repetitions, runner, place, listed):
    client, watch = f"{binaries}/client", neighbor(place[0])
    for number, cpus in enumerate(MACHINES):
        become(cpus, listed)
        capacity = {}
        for spin, is_near in dict.fromkeys(cell[:2] for cell in SPINS):
            guess = 64 * max(64, int(1e6 / (spin + 12) / (2 if is_near else 1) * 1.5 / 64))
            rates = [g.measure(client, f"{echoes}/due --spin-us={spin} --spin-every=1", place, 64, 64, 0, total=guess, watch=watch if is_near else None)["rps"] for _ in range(3)]
            capacity[spin, is_near] = statistics.median(rates)
            say(kind="capacity", place=f"m{cpus}-spin{spin}{'-near' if is_near else ''}", clients=64, batch=64, due=capacity[spin, is_near])
        for repetition in range(repetitions):
            for cell, (spin, is_near, share) in enumerate(SPINS):
                rate = int(capacity[spin, is_near] * share)
                total = 64 * max(64, int((rate or capacity[spin, is_near]) * SECONDS / 64))
                for name in g.balanced(ARMS["spin"], runner * repetitions * len(MACHINES) + number * repetitions + repetition + cell):
                    row = g.measure(client, f"{echoes}/{name} --spin-us={spin} --spin-every=1", place, 64, 64, rate, total=total, watch=watch if is_near else None)
                    row.pop("trace", None)
                    say(kind="fixed" if share else "free", server=name, place=f"m{cpus}-spin{spin}{'-near' if is_near else ''}", clients=64, batch=64, share=share, rate=rate,
                        repetition=repetition, **row)


def main():
    binaries, echoes, part, repetitions, runner = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
    found = g.layouts()
    place = found["split"] if part == "two" else found["one"]
    with tempfile.TemporaryDirectory() as folder:
        listed = Path(folder) / "online"
        listed.write_text(ONLINE.read_text())
        listed.chmod(0o644)
        Path(folder).chmod(0o755)
        subprocess.run(["sudo", "mount", "--bind", str(listed), str(ONLINE)], check=True)
        try:
            if part == "spin":
                spin(binaries, echoes, repetitions, runner, place, listed)
            else:
                near(part, binaries, repetitions, runner, place, listed)
        finally:
            subprocess.run(["sudo", "umount", str(ONLINE)], check=True)


main()

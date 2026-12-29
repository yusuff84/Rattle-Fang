"""How many overlaps in ten milliseconds should let the workers call on demand? The reviewed code (now) needs 20 and always saves breaks. The new ones need 20, 100 and 150 (t20, t100, t150),
and below that they save breaks only after long ones. Arguments: binaries, test servers, part, repetitions, number of this runner."""
import json, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

SLICE = "/sys/kernel/debug/sched/base_slice_ns"
NEW = ["t20", "t100", "t150"]
# clients, requests per connection, share of the capacity of the slower of the first server and Axum, or 0 for no limit
NEAR = {"one": [(64, 64, 0.4), (64, 64, 0.7), (64, 64, 0.85), (1024, 64, 0.85), (64, 64, 0)],
        "two": [(64, 64, 0.4), (64, 64, 0.7), (1024, 64, 0.7), (256, 1, 0.7), (64, 64, 0)]}
SPINS = {"one": [8, 15, 30]}
LOW = {"one": [(256, 12000, False), (1024, 13500, False), (256, 20000, False), (256, 30000, False), (256, 12000, True)],
       "split": [(16, 12000, False), (16, 24000, False), (64, 24000, False), (256, 40000, False)]}


def say(row, **about):
    output = row.pop("output", "")
    row.pop("trace", None)
    row.pop("sent", None)
    # See rules167.py. The warm-up is part of it.
    seen = [line.split()[1:] for line in output.splitlines() if line.startswith("pace ")]
    if seen:
        row["pace"] = [int(value) for value in seen[-1]]
    print(json.dumps({**about, **row}), flush=True)


def large(program, cpus):
    """Another client that asks for a large response three times per second."""
    def start(port):
        process = subprocess.Popen(["taskset", "-c", cpus, program, str(port), "large", "0", "3"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

        def end():
            process.communicate(timeout=30)
            assert process.returncode == 0, process.returncode
        return end
    return start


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


def cells(place, names, cases, repetitions, runner, folder, watch=None, suffix="", seconds=3.5):
    """Cases: name, options of the server, clients, requests per connection, share. The capacity is that of the first server and of Axum, if it takes part."""
    client, capacity = f"{folder}/client", {}
    for name, options, clients, batch, _ in cases:
        if (name, clients, batch) in capacity:
            continue
        rates = [statistics.median(g.measure(client, f"{folder}/{server}{options}", place, clients, batch, 0, total=65536 if not options else 32768, watch=watch)["rps"] for _ in range(3))
                 for server in (names[0], *(["axum"] if "axum" in names else []))]
        capacity[name, clients, batch] = min(rates)
        print(json.dumps(dict(kind="capacity", place=name + suffix, clients=clients, batch=batch, rates=rates)), flush=True)
    for repetition in range(repetitions):
        for cell, (name, options, clients, batch, share) in enumerate(cases):
            rate = int(capacity[name, clients, batch] * share)
            # The client accepts at most 4,096 requests per connection slot.
            total = clients * batch * min(4096 // batch, max(2, round((rate or capacity[name, clients, batch]) * seconds / clients / batch)))
            for server in g.balanced(names, runner * repetitions + repetition + cell):
                row = g.measure(client, f"{folder}/{server}{options}", place, clients, batch, rate, total=total, watch=watch, keep=True)
                say(row, kind="fixed" if share else "free", server=server, place=name + suffix, clients=clients, batch=batch, share=share, rate=rate, repetition=repetition)


def low(place, name, repetitions, runner, folder):
    """Low loads. The rates do not depend on the machine."""
    servers = ["due", "copy", "now", *NEW]
    for repetition in range(repetitions):
        for cell, (clients, rate, is_large) in enumerate(LOW[name]):
            # The test server of Axum has no large response.
            for server in g.balanced(servers if is_large else [*servers, "axum"], runner * repetitions + repetition + cell):
                row = g.measure(f"{folder}/client", f"{folder}/{server}{' --large' if is_large else ''}", place, clients, 64, rate, total=min(rate * 8, 4096 * clients) // clients * clients,
                                watch=large(f"{folder}/peer", place[1]) if is_large else None, keep=True)
                say(row, kind="fixed", server=server, place=f"{name}-large-3" if is_large else f"{name}-plain", clients=clients, batch=64, share=rate, rate=rate, repetition=repetition)


def main():
    binaries, echoes, part, repetitions, runner = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
    found = g.layouts()
    kind, place_name = part.split("-", 1)
    place = {"one": found["one"], "two": found["split"], "split": found["split"]}[place_name]
    if kind == "low":
        low(place, place_name, repetitions, runner, echoes)
    elif kind == "load":
        cases = [(f"load{place_name}", "", clients, 64, share) for clients in (64, 256, 1024) for share in (0.5, 0.65, 0.8)]
        cells(place, ["due", "now", *NEW, "axum"], cases, repetitions, runner, binaries)
    elif kind == "echo":
        # The other process runs where the client runs.
        echo = subprocess.Popen(["taskset", "-c", place[1], f"{echoes}/echo"], stdout=subprocess.PIPE, text=True)
        try:
            port = echo.stdout.readline().strip()
            cases = [(f"{place_name}-echo", f" --echo={port}", clients, 64, share) for clients in (64, 256) for share in (0.4, 0.7)]
            cells(place, ["due", "copy", "now", *NEW], cases, repetitions, runner, echoes)
        finally:
            echo.kill()
            echo.wait()
    elif kind == "spin":
        cases = [(f"{place_name}-spin{spin}", f" --spin-us={spin} --spin-every=1", 64, 64, share) for spin in SPINS[place_name] for share in (0.4, 0.7)]
        cells(place, ["due", "copy", "now", *NEW], cases, repetitions, runner, echoes)
    elif kind == "near":
        for number, slice_ns in enumerate((700_000, 1_400_000, 2_100_000, 2_800_000)):
            set_slice(slice_ns)
            cases = [(f"near{place_name}", "", *cell) for cell in NEAR[place_name]]
            cells(place, ["due", "now", *NEW, "axum"], cases, repetitions, runner + number, binaries, neighbor(place[0]), suffix=f"-{slice_ns / 1e6:.1f}")
    elif kind == "nearspin":
        for number, slice_ns in enumerate((700_000, 2_100_000, 2_800_000)):
            set_slice(slice_ns)
            cases = [(f"near{place_name}spin{spin}", f" --spin-us={spin} --spin-every=1", 64, 64, 0.7) for spin in (15, 30, 110)]
            cells(place, ["due", "copy", "now", *NEW], cases, repetitions, runner + number, echoes, neighbor(place[0]), suffix=f"-{slice_ns / 1e6:.1f}")
    else:
        raise SystemExit(part)


main()

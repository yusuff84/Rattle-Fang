"""Three rules, both parts with their former rule, and pull request 552 twice, on one server CPU of one type of processor.
Arguments: echo servers, repetitions, number of this runner."""
import json, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

RULES = ["now", "mode", "since"]
SECONDS = 3.5


def say(row, **about):
    output = row.pop("output", "")
    row.pop("trace", None)
    row.pop("sent", None)
    # Time that the pool has seen, time on demand, surprises, yields in advance and on demand. The warm-up is part of it.
    seen = [line.split()[1:] for line in output.splitlines() if line.startswith("pace ")]
    if seen:
        row["pace"] = [int(value) for value in seen[-1]]
    print(json.dumps({**about, **row}), flush=True)


def cells(place_name, place, names, cases, repetitions, runner, folder, watch=None, before=None, suffix=""):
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
            total = clients * batch * max(2, round((rate or capacity[name, clients, batch]) * SECONDS / clients / batch))
            for server in g.balanced(names, runner * repetitions + repetition + cell):
                row = g.measure(client, f"{folder}/{server}{options}", place, clients, batch, rate, total=total, watch=watch, keep=True)
                say(row, kind="fixed" if share else "free", server=server, place=name + suffix, clients=clients, batch=batch, share=share, rate=rate, repetition=repetition)


def main():
    echoes, repetitions, runner = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    place = g.layouts()["one"]
    # The other process runs where the client runs.
    echo = subprocess.Popen(["taskset", "-c", place[1], f"{echoes}/echo"], stdout=subprocess.PIPE, text=True)
    try:
        port = echo.stdout.readline().strip()
        cases = [("one-echo", f" --echo={port}", clients, 64, share) for clients in (64, 256) for share in (0.4, 0.7)]
        cases += [(f"one-spin{spin}", f" --spin-us={spin} --spin-every=1", 64, 64, share) for spin, share in ((8, 0.4), (15, 0.4), (15, 0.7), (30, 0.4), (50, 0.4))]
        cases += [("one-plain", "", clients, 64, 0.4) for clients in (64, 1024)]
        cells("one", place, ["due", "copy", *RULES, "old"], cases, repetitions, runner, echoes)
    finally:
        echo.kill()
        echo.wait()


main()

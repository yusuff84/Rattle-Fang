"""How much of the latency comes from the client and the machine. Arguments: binaries, part, repetitions."""
import json, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per connection, requests per second or share of the capacity of the slower server
FIXED = {"one": [(1024, 64, 13500), (1024, 64, 24000), (1024, 64, 0.8), (256, 64, 0.8), (64, 64, 0.8), (256, 1, 0.6)],
         "split": [(64, 64, 0.5), (64, 64, 0.8), (256, 64, 0.8), (1024, 64, 0.65), (1024, 64, 0.8), (64, 1, 0.6)],
         "shared": [(64, 64, 0.8), (256, 64, 0.65), (1024, 64, 0.8), (64, 1, 0.6)]}
FREE = {"one": [(1024, 64)], "split": [(64, 64)], "shared": [(256, 64)]}
NAMES = {"one": ["due", "accept", "far"], "split": ["due", "b150"], "shared": ["due", "b150"]}


def servers(binaries, names):
    every = {"far": f"{binaries}/lazy --watch=6", "b150": f"{binaries}/lazy --watch=8", "floor-shared": f"{binaries}/floor shared", "floor-own": f"{binaries}/floor own",
             "floor-20": f"{binaries}/floor shared 20", "floor-spin": f"{binaries}/floor shared 1000000"}
    return {name: every.get(name, f"{binaries}/{name}") for name in names}


def turned(names, repetition):
    turn = repetition % len(names)
    order = names[turn:] + names[:turn]
    return order if repetition % 2 else order[::-1]


def say(**row):
    probes = [json.loads(line[6:]) for line in row.pop("output", "").splitlines() if line.startswith("PROBE ")]
    row.pop("sent", None)
    if probes:
        row["probe"] = probes[-1]
        row["probes"] = len(probes)
    print(json.dumps(row), flush=True)


def rates(binaries, place_name, repetitions):
    client, commands, place, capacity = f"{binaries}/client", servers(binaries, [*NAMES[place_name], "axum", "floor-shared", "floor-own", "floor-20", "floor-spin"]), g.layouts()[place_name], {}
    capacity_of = servers(binaries, ["due", "axum"])
    for clients, batch in dict.fromkeys(cell[:2] for cell in FIXED[place_name]):
        found = {name: statistics.median(g.measure(client, command, place, clients, batch, 0, total=65536 if batch == 1 else 131072)["rps"] for _ in range(3))
                 for name, command in capacity_of.items()}
        capacity[clients, batch] = min(found.values())
        say(kind="capacity", place=place_name, clients=clients, batch=batch, **found)
    for repetition in range(repetitions):
        order = turned(list(commands), repetition)
        for clients, batch, share in FIXED[place_name]:
            rate = share if share > 1 else int(capacity[clients, batch] * share)
            for name in order:
                row = g.measure(client, commands[name], place, clients, batch, rate, total=65536 if batch == 1 else 131072 if place_name == "one" else 196608, keep=True)
                say(kind="fixed", server=name, place=place_name, clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)
        for clients, batch in FREE[place_name]:
            for name in order:
                row = g.measure(client, commands[name], place, clients, batch, 0, total=196608, keep=True)
                say(kind="free", server=name, place=place_name, clients=clients, batch=batch, repetition=repetition, **row)


def main():
    rates(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]))


main()

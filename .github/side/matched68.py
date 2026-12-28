"""One request per connection again: two copies of the head against two copies of its base. Arguments: binaries, placement, repetitions, number of this runner."""
import json, shutil, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per connection, requests per second or share of the capacity of the slower server
FIXED = {"one": [(256, 1, 0.6)],
         "split": [(64, 64, 0.5), (64, 64, 0.8), (256, 64, 24000), (256, 64, 0.8), (1024, 64, 24000), (1024, 64, 0.65), (1024, 64, 0.8), (64, 1, 0.6)],
         "shared": [(64, 64, 0.8), (256, 64, 0.65), (1024, 64, 0.8), (64, 1, 0.6)]}
FREE = {"one": [(256, 1)], "split": [(64, 64), (256, 1)], "shared": [(256, 64), (256, 1), (16, 64)]}
NAMES = {place: ["base", "same", "head", "twin"] for place in ("one", "split", "shared")}
CALIBRATED = ("base", "axum")  # As before, the slower one sets the rates.


def fresh(binaries, name):
    """A new copy of the file of a server. A file that stays keeps the same memory pages for the whole job, and so gives one server the
    same small advantage in every round. The server of the previous sample has ended."""
    path = binaries / "server"
    path.unlink(missing_ok=True)
    shutil.copyfile(binaries / name, path)
    path.chmod(0o755)
    return str(path)


def say(**row):
    print(json.dumps(row), flush=True)


def rates(binaries, place_name, repetitions, runner):
    client, names, place, capacity = f"{binaries}/client", NAMES[place_name], g.layouts()[place_name], {}
    for clients, batch in dict.fromkeys(cell[:2] for cell in FIXED[place_name]):
        found = {name: statistics.median(g.measure(client, fresh(binaries, name), place, clients, batch, 0, total=65536 if batch == 1 else 131072)["rps"] for _ in range(3))
                 for name in CALIBRATED}
        capacity[clients, batch] = min(found.values())
        say(kind="capacity", place=place_name, clients=clients, batch=batch, **found)
    for repetition in range(repetitions):
        turn = runner * repetitions + repetition
        for cell, (clients, batch, share) in enumerate(FIXED[place_name]):
            rate = share if share > 1 else int(capacity[clients, batch] * share)
            for name in g.balanced(names, turn + cell):
                row = g.measure(client, fresh(binaries, name), place, clients, batch, rate, total=98304 if batch == 1 else 131072 if place_name == "one" else 262144)
                say(kind="fixed", server=name, place=place_name, clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)
        for cell, (clients, batch) in enumerate(FREE[place_name]):
            for name in g.balanced(names, turn + cell):
                row = g.measure(client, fresh(binaries, name), place, clients, batch, 0, total=65536 if batch == 1 else min(196608, clients * 4096))
                say(kind="free", server=name, place=place_name, clients=clients, batch=batch, repetition=repetition, **row)


def main():
    rates(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))


main()

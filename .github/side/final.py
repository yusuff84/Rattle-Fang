"""The final code against its base, a second copy of the base, its parts and Axum. Arguments: binaries, part, repetitions, number of this runner."""
import json, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per connection, requests per second or share of the capacity of the slower server
FIXED = {"one": [(1024, 64, 13500), (1024, 64, 17500), (1024, 64, 24000), (1024, 64, 0.8), (256, 64, 0.8), (64, 64, 0.8), (256, 1, 0.3), (256, 1, 0.6), (256, 1, 0.8)],
         "split": [(16, 64, 0.5), (64, 64, 0.5), (64, 64, 0.8), (256, 64, 0.8), (1024, 64, 0.65), (1024, 64, 0.8), (64, 1, 0.6), (256, 1, 0.6)],
         "shared": [(64, 64, 0.8), (256, 64, 0.65), (1024, 64, 0.8), (64, 1, 0.6)]}
FREE = {"one": [(256, 1), (1024, 64), (16, 64)], "split": [(64, 64), (256, 1), (16, 64), (16, 1), (64, 1), (256, 64), (1024, 64), (16, 16), (64, 16), (256, 16)], "shared": [(256, 64), (256, 1), (16, 64)]}
# Both sides on the same two CPUs, as on a small virtual machine.
FIXED["pair"] = [(64, 64, 0.5), (64, 64, 0.8), (1024, 64, 0.65), (64, 1, 0.6), (256, 1, 0.6)]
FREE["pair"] = [(64, 64), (256, 1)]


def places():
    found = g.layouts()
    found["pair"] = (found["split"][0], found["split"][0])
    return found


def servers(binaries, part):
    return {name: f"{binaries}/{name}" for name in g.arms(part, True)}


def say(**row):
    print(json.dumps(row), flush=True)


def rates(binaries, place_name, repetitions, runner):
    client, commands, place, capacity = f"{binaries}/client", servers(binaries, place_name), places()[place_name], {}
    for clients, batch in dict.fromkeys(cell[:2] for cell in FIXED[place_name]):
        found = {name: statistics.median(g.measure(client, commands[name], place, clients, batch, 0, total=65536 if batch == 1 else min(131072, clients * 4096))["rps"] for _ in range(3))
                 for name in ("base", "axum")}
        capacity[clients, batch] = min(found.values())
        say(kind="capacity", place=place_name, clients=clients, batch=batch, **found)
    for repetition in range(repetitions):
        row_ = runner * repetitions + repetition
        for cell, (clients, batch, share) in enumerate(FIXED[place_name]):
            rate = share if share > 1 else int(capacity[clients, batch] * share)
            for name in g.balanced(list(commands), row_ + cell):
                row = g.measure(client, commands[name], place, clients, batch, rate, total=98304 if batch == 1 else min(131072 if place_name == "one" else 262144, clients * 4096))
                say(kind="fixed", server=name, place=place_name, clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)
        for cell, (clients, batch) in enumerate(FREE[place_name]):
            for name in g.balanced(list(commands), row_ + cell):
                row = g.measure(client, commands[name], place, clients, batch, 0, total=65536 if batch == 1 else min(196608, clients * 4096))
                say(kind="free", server=name, place=place_name, clients=clients, batch=batch, repetition=repetition, **row)


def neighbor(cpus):
    """Another program that never sleeps on the CPUs of the server."""
    def start(_):
        process = subprocess.Popen(["taskset", "-c", cpus, "sh", "-c", "while :; do :; done"])

        def end():
            process.kill()
            process.wait()
        return end
    return start


def neighbors(binaries, repetitions, runner):
    client = f"{binaries}/client"
    for place_name in ("split", "one"):
        commands, place = servers(binaries, place_name), g.layouts()[place_name]
        for clients, batch in ((64, 64), (1024, 64), (256, 1)):
            found = {name: statistics.median(g.measure(client, commands[name], place, clients, batch, 0, total=65536, watch=neighbor(place[0]))["rps"] for _ in range(3))
                     for name in ("base", "axum")}
            say(kind="capacity", place=f"{place_name}-neighbor", clients=clients, batch=batch, **found)
            for repetition in range(repetitions):
                for share in (0.4, 0.7):
                    rate = int(min(found.values()) * share)
                    for name in g.balanced(list(commands), runner * repetitions + repetition):
                        row = g.measure(client, commands[name], place, clients, batch, rate, total=65536, watch=neighbor(place[0]))
                        row.pop("trace", None)
                        say(kind="fixed", server=name, place=f"{place_name}-neighbor", clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)


def quiet(binaries, repetitions, runner):
    """Low rates. The workers call on demand only from about 2,000 reports per second on."""
    client, places = f"{binaries}/client", g.layouts()
    for repetition in range(repetitions):
        for place_name in ("split", "shared", "one"):
            for cell, (clients, rate) in enumerate(((64, 1000), (64, 2500), (64, 8000), (1024, 8000))):
                for name in g.balanced(g.arms(place_name, True), runner * repetitions + repetition + cell):
                    row = g.measure(client, f"{binaries}/{name}", places[place_name], clients, 64, rate, total=rate * 8 // clients * clients)
                    say(kind="fixed", server=name, place=f"{place_name}-quiet", clients=clients, batch=64, share=rate, rate=rate, repetition=repetition, **row)


def main():
    binaries, part, repetitions, runner = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
    if part == "neighbors":
        neighbors(binaries, repetitions, runner)
    elif part == "quiet":
        quiet(binaries, repetitions, runner)
    else:
        rates(binaries, part, repetitions, runner)


main()

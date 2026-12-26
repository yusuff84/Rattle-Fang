"""One active worker that also accepts on several CPUs, against the separate acceptor and Axum. Arguments: binaries, part, repetitions."""
import json, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per connection, requests per second or share of the capacity of the slower server
FIXED = {"one": [(1024, 64, 13500), (1024, 64, 17500), (1024, 64, 24000), (1024, 64, 0.8), (256, 64, 0.8), (64, 64, 0.8), (256, 1, 0.6)],
         "split": [(64, 64, 0.8), (256, 64, 0.8), (1024, 64, 0.65), (1024, 64, 0.8), (64, 1, 0.6), (256, 1, 0.6)],
         "shared": [(64, 64, 0.8), (1024, 64, 0.8), (64, 1, 0.6), (256, 1, 0.6)]}
FREE = {"one": [(256, 1), (1024, 64)], "split": [(64, 64), (256, 1)], "shared": [(64, 1), (256, 64), (256, 1)]}
# near and far: the alarm after 200 or 1000 microseconds, and no call before it. b50 and b150: the alarm
# after 1000, and a call for a free CPU by a worker that has not slept for 50 or 150 microseconds.
NAMES = {"one": ["due", "accept", "near", "far", "axum"], "split": ["due", "b50", "own", "axum"],
         "shared": ["due", "b50", "own", "axum"], "blocked": ["due", "near", "far", "b50"]}


def servers(binaries, part):
    lazy = f"{binaries}/lazy"
    every = {"due": f"{binaries}/due", "accept": lazy, "near": f"{lazy} --watch=5", "far": f"{lazy} --watch=6",
             "b50": f"{lazy} --watch=7", "b150": f"{lazy} --watch=8", "own": f"{lazy} --watch=9", "axum": f"{binaries}/axum"}
    return {name: every[name] for name in NAMES[part]}


def turned(names, repetition):
    turn = repetition % len(names)
    order = names[turn:] + names[:turn]
    return order if repetition % 2 else order[::-1]


def say(**row):
    print(json.dumps(row), flush=True)


def rates(binaries, place_name, repetitions):
    client, commands, place, capacity = f"{binaries}/client", servers(binaries, place_name), g.layouts()[place_name], {}
    for clients, batch in dict.fromkeys(cell[:2] for cell in FIXED[place_name]):
        found = {name: statistics.median(g.measure(client, commands[name], place, clients, batch, 0, total=65536 if batch == 1 else 131072)["rps"] for _ in range(3))
                 for name in ("due", "axum")}
        capacity[clients, batch] = min(found.values())
        say(kind="capacity", place=place_name, clients=clients, batch=batch, **found)
    for repetition in range(repetitions):
        order = turned(list(commands), repetition)
        for clients, batch, share in FIXED[place_name]:
            rate = share if share > 1 else int(capacity[clients, batch] * share)
            for name in order:
                row = g.measure(client, commands[name], place, clients, batch, rate, total=98304 if batch == 1 else 131072 if place_name == "one" else 262144)
                say(kind="fixed", server=name, place=place_name, clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)
        for clients, batch in FREE[place_name]:
            for name in order:
                row = g.measure(client, commands[name], place, clients, batch, 0, total=65536 if batch == 1 else 196608)
                say(kind="free", server=name, place=place_name, clients=clients, batch=batch, repetition=repetition, **row)


def blocked(binaries, repetitions):
    """Requests whose handlers do not wait, while a few clients keep other handlers blocked."""
    client, commands = f"{binaries}/client", servers(binaries, "blocked")  # The Axum server has no handler that blocks.
    places = g.layouts()
    for repetition in range(repetitions):
        for place_name in ("one", "split"):
            place = places[place_name]
            for wait, blockers in ((1, 8), (20, 8), (20, 40)):
                for name in turned(list(commands), repetition):
                    others = []

                    def start(port):
                        others.append(subprocess.Popen(["taskset", "-c", place[1], client, "-port", str(port), "-clients", str(blockers), "-requests", "1000000",
                                                        "-batch", "64", "-workload", "json"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
                        return lambda: others[-1].kill() or others[-1].wait()

                    rate = 12000 if place_name == "one" else 24000
                    try:
                        row = g.measure(client, f"{commands[name]} --wait-ms={wait} --mixed", place, 256, 64, rate, total=65536, watch=start)
                    finally:
                        for other in others:
                            other.kill()
                            other.wait()
                    say(kind="fixed", server=name, place=f"{place_name}-wait{wait}-by{blockers}", clients=256, batch=64, share=rate, rate=rate, repetition=repetition, **row)


def main():
    binaries, part, repetitions = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
    if part == "blocked":
        blocked(binaries, repetitions)
    else:
        rates(binaries, part, repetitions)


main()

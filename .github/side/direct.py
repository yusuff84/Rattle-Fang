"""One server CPU: does it help to serve the first request of a new connection at once? Each pair differs in one factor:
q9 and q59 always call in advance, q0 and q50 call on demand, and q5x serve the first new connection at once.
Arguments: binaries, binaries with an echo mode, repetitions."""
import json, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per connection, requests per second or share of the capacity of the slower server
FIXED = [(256, 1, 0.6), (256, 1, 0.8), (64, 1, 0.6), (64, 64, 0.8), (256, 64, 0.8), (1024, 64, 0.65), (1024, 64, 13500), (1024, 64, 24000)]
FREE = [(256, 1), (64, 64), (1024, 64)]
RULES = ["q9", "q59", "q0", "q50"]


def turned(names, repetition):
    turn = repetition % len(names)
    order = names[turn:] + names[:turn]
    return order if repetition % 2 else order[::-1]


def say(**row):
    probes = [json.loads(line[6:]) for line in row.pop("output", "").splitlines() if line.startswith("PROBE ")]
    row.pop("sent", None)
    if probes:
        row["probe"] = probes[-1]
    print(json.dumps(row), flush=True)


def main():
    binaries, echoes, repetitions = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
    client, place = f"{binaries}/client", g.layouts()["one"]
    rules = {name: f"{binaries}/direct --pace={int(name[1:]):02}" for name in RULES}
    commands = {"due": f"{binaries}/due", **rules, "axum": f"{binaries}/axum"}
    capacity = {}
    for clients, batch in dict.fromkeys(cell[:2] for cell in FIXED):
        found = {name: statistics.median(g.measure(client, commands[name], place, clients, batch, 0, total=65536 if batch == 1 else 131072)["rps"] for _ in range(3))
                 for name in ("due", "axum")}
        capacity[clients, batch] = min(found.values())
        say(kind="capacity", place="one", clients=clients, batch=batch, **found)
    echo = subprocess.Popen(["taskset", "-c", place[1], f"{echoes}/echo"], stdout=subprocess.PIPE, text=True)
    port = echo.stdout.readline().strip()
    try:
        waiting = {"due": f"{echoes}/due --echo={port}", **{name: f"{command} --echo={port}" for name, command in rules.items()}}
        most = statistics.median(g.measure(client, waiting["due"], place, 64, 64, 0, total=65536)["rps"] for _ in range(3))
        for repetition in range(repetitions):
            order = turned(list(commands), repetition)
            for clients, batch, share in FIXED:
                rate = share if share > 1 else int(capacity[clients, batch] * share)
                for name in order:
                    row = g.measure(client, commands[name], place, clients, batch, rate, total=65536 if batch == 1 else 131072, keep=True)
                    say(kind="fixed", server=name, place="one", clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)
            for clients, batch in FREE:
                for name in order:
                    row = g.measure(client, commands[name], place, clients, batch, 0, total=65536 if batch == 1 else 196608, keep=True)
                    say(kind="free", server=name, place="one", clients=clients, batch=batch, repetition=repetition, **row)
            order = turned(list(waiting), repetition)
            for name in order:
                row = g.measure(client, waiting[name], place, 64, 64, int(most * 0.7), total=65536, keep=True)
                say(kind="fixed", server=name, place="one-echo", clients=64, batch=64, share=0.7, rate=int(most * 0.7), repetition=repetition, **row)
            for name in order:
                row = g.measure(client, waiting[name], place, 64, 64, 0, total=131072, keep=True)
                say(kind="free", server=name, place="one-echo", clients=64, batch=64, repetition=repetition, **row)
    finally:
        echo.kill()
        echo.wait()


main()

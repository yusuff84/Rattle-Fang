"""Compare the rules that end calls on demand. q9 never calls on demand. Arguments: binaries, binaries with short waits, part, repetitions."""
import json, statistics, subprocess, sys, threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# clients, requests per connection, requests per second or share of the capacity of the slower server
FIXED = {"one": [(1024, 64, 13500), (1024, 64, 24000), (1024, 64, 0.8), (256, 64, 0.8), (64, 64, 0.8), (256, 1, 0.6)],
         "split": [(64, 64, 0.5), (64, 64, 0.8), (256, 64, 0.8), (1024, 64, 0.65), (1024, 64, 0.8), (64, 1, 0.6)],
         "shared": [(64, 64, 0.8), (256, 64, 0.65), (1024, 64, 0.8), (64, 1, 0.6)]}
FREE = {"one": [(1024, 64), (64, 64)], "split": [(64, 64), (1024, 64)], "shared": [(256, 64), (16, 64)]}
RULES = [f"q{number}" for number in (9, 0, 1, 2, 3, 4)]
NAMES = {"one": ["accept", *RULES, "axum"], "split": ["due", *RULES, "axum"], "shared": ["due", *RULES, "axum"]}


def servers(binaries, names):
    every = {f"q{n}": f"{binaries}/rules --pace={n}" for n in range(10)}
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
    client, commands, place, capacity = f"{binaries}/client", servers(binaries, NAMES[place_name]), g.layouts()[place_name], {}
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
                # The client sends at most 4096 requests per connection slot.
                row = g.measure(client, commands[name], place, clients, batch, 0, total=min(196608, clients * 4096), keep=True)
                say(kind="free", server=name, place=place_name, clients=clients, batch=batch, repetition=repetition, **row)


def blockers(client, cpus, count):
    """Clients that keep handlers blocked. The load client sends at most 4096 requests per client, so it runs again and again."""
    def start(port):
        stop, current, runs = threading.Event(), [], []

        def run():
            while not stop.is_set():
                process = subprocess.Popen(["taskset", "-c", cpus, client, "-port", str(port), "-clients", str(count), "-requests", "4096", "-batch", "64",
                                            "-workload", "json"], stdout=subprocess.DEVNULL)
                current[:] = [process]
                runs.append(process.wait())

        thread = threading.Thread(target=run)
        thread.start()

        def end():
            stop.set()
            while thread.is_alive():
                current[0].kill()
                thread.join(0.05)
            assert all(code in (0, -9) for code in runs), runs
            return len(runs)
        return end
    return start


def waits(binaries, echoes, repetitions):
    client, places = f"{binaries}/client", g.layouts()
    names = ["due", "q9", "q0", "q1", "q2", "q3"]
    commands = servers(binaries, names)
    for repetition in range(repetitions):
        for place_name, rate in (("one", 12000), ("split", 24000), ("shared", 24000)):
            for wait, count in ((1, 8), (20, 8), (20, 40)):
                for name in turned(names, repetition):
                    row = g.measure(client, f"{commands[name]} --wait-ms={wait} --mixed", places[place_name], 256, 64, rate, total=65536, keep=True,
                                    watch=blockers(client, places[place_name][1], count))
                    say(kind="fixed", server=name, place=f"{place_name}-wait{wait}-by{count}", clients=256, batch=64, share=rate, rate=rate, repetition=repetition, **row)
    names = ["due", "q9", "q0", "q1", "q2", "q3"]
    for place_name in ("one", "split", "shared"):
        place = places[place_name]
        # The other process runs where the client runs.
        echo = subprocess.Popen(["taskset", "-c", place[1], f"{echoes}/echo"], stdout=subprocess.PIPE, text=True)
        port = echo.stdout.readline().strip()
        try:
            commands = {name: f"{echoes}/due" if name == "due" else f"{binaries}/rules --pace={name[1]}" for name in names}
            commands = {name: f"{command} --echo={port}" for name, command in commands.items()}
            capacity = statistics.median(g.measure(client, commands["due"], place, 64, 64, 0, total=65536)["rps"] for _ in range(3))
            for repetition in range(repetitions):
                order = turned(names, repetition)
                for name in order:
                    row = g.measure(client, commands[name], place, 64, 64, int(capacity * 0.7), total=65536, keep=True)
                    say(kind="fixed", server=name, place=f"{place_name}-echo", clients=64, batch=64, share=0.7, rate=int(capacity * 0.7), repetition=repetition, **row)
                for name in order:
                    row = g.measure(client, commands[name], place, 64, 64, 0, total=131072, keep=True)
                    say(kind="free", server=name, place=f"{place_name}-echo", clients=64, batch=64, repetition=repetition, **row)
        finally:
            echo.kill()
            echo.wait()


def awake(cpu):
    """Keep the CPU of the server from sleeping. A process of the idle class gives way to every other one at once."""
    def start(_):
        process = subprocess.Popen(["chrt", "-i", "0", "taskset", "-c", cpu, "sh", "-c", "while :; do :; done"])

        def end():
            process.kill()
            process.wait()
        return end
    return start


def sleeps(binaries, repetitions):
    """Whether rare long delays come from a CPU that has to wake up."""
    client, place = f"{binaries}/client", g.layouts()["one"]
    commands = servers(binaries, ["due", "accept", "q9", "q0", "axum"])
    for repetition in range(repetitions):
        for rate in (13500, 17500, 24000):
            for is_awake in turned([False, True], repetition):
                for name in turned(list(commands), repetition):
                    row = g.measure(client, commands[name], place, 1024, 64, rate, total=131072, keep=True, watch=awake(place[0]) if is_awake else None)
                    row.pop("trace", None)
                    say(kind="fixed", server=name, place="one-awake" if is_awake else "one-asleep", clients=1024, batch=64, share=rate, rate=rate,
                        repetition=repetition, **row)


def main():
    binaries, echoes, part, repetitions = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4])
    if part == "waits":
        waits(binaries, echoes, repetitions)
    elif part == "sleeps":
        sleeps(binaries, repetitions)
    else:
        rates(binaries, part, repetitions)


main()

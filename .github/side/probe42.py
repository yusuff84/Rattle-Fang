"""Less work for each request, in every kind of load. Arguments: binaries, echo binaries, part, repetitions, number of this runner."""
import json, socket, statistics, subprocess, sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

BINARIES, ECHOES, PART, REPETITIONS, RUNNER = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
CLIENT, PLACES = f"{BINARIES}/client", g.layouts()


def say(**row):
    print(json.dumps(row), flush=True)


def one(name, command, place, label, clients, batch, share, rate, total, repetition, watch=None):
    row = g.measure(CLIENT, command, PLACES[place], clients, batch, rate, total=total // clients * clients, keep=True, watch=watch)
    row.pop("sent")
    # The builds that call on demand tell how long they did so and what ended it.
    for line in row.pop("output").splitlines():
        if line.startswith("pace "):
            row["pace"] = [int(x) for x in line.split()[1:]]
    if "trace" in row:
        row["watched"] = row.pop("trace")
    say(kind="fixed" if rate else "free", server=name, place=label, clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)


def capacity(commands, names, place, clients, batch):
    """The slower server sets the rate."""
    found = {name: statistics.median(g.measure(CLIENT, commands[name], PLACES[place], clients, batch, 0, total=65536)["rps"] for _ in range(3)) for name in names}
    say(kind="capacity", place=place, clients=clients, batch=batch, **found)
    return min(found.values())


def slow_requests(pause):
    """Sends one request to the slow handler at a time, each on a new connection."""
    def start(port):
        stop, count = threading.Event(), [0]

        def run():
            while not stop.wait(pause):
                with socket.create_connection(("127.0.0.1", port), timeout=10) as wire:
                    wire.sendall(b"GET /json HTTP/1.0\r\n\r\n")
                    answer = b""
                    while part := wire.recv(4096):
                        answer += part
                assert answer.startswith(b"HTTP/1.0 200 "), answer[:80]
                count[0] += 1

        thread = threading.Thread(target=run)
        thread.start()

        def end():
            stop.set()
            thread.join()
            return count[0]
        return end
    return start


def blocked_handlers(count):
    """Keeps this many handlers waiting all the time."""
    def start(port):
        stop, done = threading.Event(), [0] * count

        def run(number):
            while not stop.is_set():
                with socket.create_connection(("127.0.0.1", port), timeout=10) as wire:
                    wire.sendall(b"GET /json HTTP/1.0\r\n\r\n")
                    answer = b""
                    while part := wire.recv(4096):
                        answer += part
                assert answer.startswith(b"HTTP/1.0 200 "), answer[:80]
                done[number] += 1

        threads = [threading.Thread(target=run, args=(number,)) for number in range(count)]
        for thread in threads:
            thread.start()
        time.sleep(0.3)

        def end():
            stop.set()
            for thread in threads:
                thread.join()
            return sum(done)
        return end
    return start


def peer(cpus, case):
    def start(port):
        process = subprocess.Popen(["taskset", "-c", cpus, f"{ECHOES}/peer", str(port), *map(str, case)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

        def end():
            out, _ = process.communicate(timeout=30)
            assert process.returncode == 0, process.returncode
            return int(out)
        return end
    return start


def rates(place, names, cells):
    commands = {name: f"{BINARIES}/{name}" for name in names}
    shares = {cell[:2] for cell in cells if 0 < cell[2] < 1}
    found = {key: capacity(commands, ("due", "axum"), place, *key) for key in sorted(shares)}
    for repetition in range(REPETITIONS):
        for number, (clients, batch, share, total) in enumerate(cells):
            rate = int(found[clients, batch] * share) if 0 < share < 1 else share
            for name in g.balanced(names, RUNNER * REPETITIONS + repetition + number):
                one(name, commands[name], place, place, clients, batch, share, rate, total, repetition)


def quiet(names):
    for repetition in range(REPETITIONS):
        for number, (clients, rate) in enumerate(((64, 2500), (64, 8000), (1024, 8000))):
            for name in g.balanced(names, RUNNER * REPETITIONS + repetition + number):
                one(name, f"{BINARIES}/{name}", "one", "one-quiet", clients, 64, rate, rate, rate * 8, repetition)


def rare(names):
    for repetition in range(REPETITIONS):
        for place, rate in (("one", 12000), ("split", 24000)):
            for number, (wait, pause) in enumerate(((1, 0.3), (20, 1.1))):
                for name in g.balanced(names, RUNNER * REPETITIONS + repetition + number):
                    one(name, f"{BINARIES}/{name} --wait-ms={wait} --mixed", place, f"{place}-rare{wait}", 256, 64, rate, rate, rate * 8, repetition, slow_requests(pause))


def asleep(names):
    """The same handler is fast, but now and then it sleeps, like one that reads something that is not in its cache."""
    for repetition in range(REPETITIONS):
        for number, (place, rate, micros, every) in enumerate((("split", 24000, 200, 500), ("split", 24000, 1000, 1000), ("split", 24000, 1000, 10000), ("one", 12000, 1000, 1000))):
            for name in g.balanced(names, RUNNER * REPETITIONS + repetition + number):
                one(name, f"{ECHOES}/{name} --sleep --spin-us={micros} --spin-every={every}", place, f"{place}-sleep{micros}/{every}", 256, 64, rate, rate, rate * 8, repetition)


def heavy(place, names, spins, echoes, late):
    process = subprocess.Popen(["taskset", "-c", PLACES[place][1], f"{ECHOES}/echo"], stdout=subprocess.PIPE, text=True)
    port, cells = process.stdout.readline().strip(), []
    try:
        for (spin, every), shares in spins:
            cells.append((f"{place}-spin{spin}/{every}", {name: f"{ECHOES}/{name} --spin-us={spin} --spin-every={every}" for name in names}, 64, shares, 65536))
        for clients, shares in echoes:
            cells.append((f"{place}-echo", {name: f"{ECHOES}/{name} --echo={port}" for name in names}, clients, shares, 98304))
        found = [capacity(commands, ("due",), place, clients, 64) if any(shares) else 0 for _, commands, clients, shares, _ in cells]
        for repetition in range(REPETITIONS):
            for number, (label, commands, clients, shares, total) in enumerate(cells):
                for step, share in enumerate(shares):
                    for name in g.balanced(names, RUNNER * REPETITIONS + repetition + number + step):
                        one(name, commands[name], place, label, clients, 64, share, int(found[number] * share), total, repetition)
            for number, case in enumerate(late):
                for name in g.balanced(names, RUNNER * REPETITIONS + repetition + number):
                    one(name, f"{ECHOES}/{name} --large", place, f"{place}-{case[0]}{case[1]}-{case[2]}", 256, 64, 24000, 24000, 24000 * 8, repetition, peer(PLACES[place][1], case))
    finally:
        process.kill()
        process.wait()


def sweep(place, names, cells):
    for repetition in range(REPETITIONS):
        for number, (clients, batch, rate) in enumerate(cells):
            for name in g.balanced(names, RUNNER * REPETITIONS + repetition + number):
                one(name, f"{BINARIES}/{name}", place, place, clients, batch, rate, rate, min(262144, rate * 8), repetition)


def rare_at(names, rates):
    """A slow request now and then among fast ones."""
    for repetition in range(REPETITIONS):
        for number, rate in enumerate(rates):
            for name in g.balanced(names, RUNNER * REPETITIONS + repetition + number):
                one(name, f"{BINARIES}/{name} --wait-ms=1 --mixed", "split", "split-rare1", 256, 64, rate, rate, rate * 6, repetition, slow_requests(0.3))


def blocked(names):
    """Fast requests that need more than one CPU, while many workers wait in slow handlers."""
    for repetition in range(REPETITIONS):
        for number, (place, rate) in enumerate((("split", 36000), ("split", 0), ("one", 12000))):
            for name in g.balanced(names, RUNNER * REPETITIONS + repetition + number):
                one(name, f"{BINARIES}/{name} --wait-ms=100 --mixed", place, f"{place}-blocked16", 64, 64, rate, rate, rate * 7 or 262144, repetition, blocked_handlers(16))


PLACES["three"] = PLACES["one"][::-1]
PARTS = {
    "split": lambda: sweep("split", ["due", "copy", "both", "full", "axum"], [(64, 64, 24000), (64, 64, 36000), (64, 64, 50000), (256, 64, 24000)]),
    "three": lambda: sweep("three", ["due", "copy", "both", "full", "axum"], [(64, 64, 24000), (64, 64, 36000)]),
    "rare": lambda: rare_at(["due", "copy", "both", "full"], [24000, 36000]),
    "blocked": lambda: blocked(["due", "copy", "both", "full"]),
    "one": lambda: rates("one", ["due", "copy", "line", "rare", "both", "full", "seldom", "axum"], [(256, 1, 0, 65536), (256, 1, 0.6, 98304), (64, 1, 0.6, 98304), (1024, 64, 0, 196608), (64, 64, 0.8, 131072), (1024, 64, 17500, 131072)]),
    "quiet": lambda: quiet(["due", "copy", "both", "full", "seldom", "axum"]),
    "sleep": lambda: asleep(["due", "copy", "both", "full", "seldom"]),
    "heavy-one": lambda: heavy("one", ["due", "copy", "line", "rare", "both", "lean", "many", "full", "seldom"], [((15, 1), (0,)), ((100, 20), (0,)), ((1000, 500), (0,))], [(64, (0,)), (256, (0,))], []),
    "heavy-split": lambda: heavy("split", ["due", "copy", "both", "full"], [((15, 1), (0.7, 0)), ((1000, 500), (0.7, 0))], [(64, (0.7, 0)), (256, (0,))], [("late", 100, 500), ("late", 1000, 3)]),
}
PARTS[PART]()

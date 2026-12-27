"""Handlers that wait briefly for another process on the same host. Arguments: binaries, repetitions, number of this runner."""
import json, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

NAMES = ["due", "copy", "single", "pace"]


def main():
    binaries, repetitions, runner = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    client, places = f"{binaries}/client", g.layouts()
    for place_name in ("split", "shared", "one"):
        place = places[place_name]
        # The other process runs where the client runs.
        echo = subprocess.Popen(["taskset", "-c", place[1], f"{binaries}/echo"], stdout=subprocess.PIPE, text=True)
        port = echo.stdout.readline().strip()
        try:
            commands = {name: f"{binaries}/{name} --echo={port}" for name in NAMES}
            for clients in (64, 256):
                capacity = statistics.median(g.measure(client, commands["due"], place, clients, 64, 0, total=65536)["rps"] for _ in range(3))
                for repetition in range(repetitions):
                    row_ = runner * repetitions + repetition
                    for cell, share in enumerate((0.4, 0.7)):
                        for name in g.balanced(NAMES, row_ + cell):
                            row = g.measure(client, commands[name], place, clients, 64, int(capacity * share), total=65536)
                            print(json.dumps(dict(kind="fixed", server=name, place=place_name, clients=clients, batch=64, share=share, rate=int(capacity * share), repetition=repetition, **row)), flush=True)
                    for name in g.balanced(NAMES, row_ + 2):
                        row = g.measure(client, commands[name], place, clients, 64, 0, total=131072)
                        print(json.dumps(dict(kind="free", server=name, place=place_name, clients=clients, batch=64, repetition=repetition, **row)), flush=True)
        finally:
            echo.kill()
            echo.wait()


main()

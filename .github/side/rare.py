"""Requests whose handlers do not wait, while the slow handler of another path runs now and then. Arguments: binaries, repetitions, number of this runner."""
import json, socket, sys, threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# Milliseconds of the slow handler, and seconds between two of its requests.
CASES = [(1, 0.3), (20, 1.1)]
RATES = {"one": 12000, "split": 24000, "shared": 24000}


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


def main():
    binaries, repetitions, runner = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    client, places = f"{binaries}/client", g.layouts()
    for repetition in range(repetitions):
        for place, rate in RATES.items():
            for cell, (wait, pause) in enumerate(CASES):
                for name in g.balanced(g.arms(place), runner * repetitions + repetition + cell):
                    row = g.measure(client, f"{binaries}/{name} --wait-ms={wait} --mixed", places[place], 256, 64, rate, total=rate * 8 // 256 * 256, watch=slow_requests(pause))
                    row["slow_requests"] = row.pop("trace")
                    print(json.dumps(dict(kind="fixed", server=name, place=f"{place}-rare{wait}", clients=256, batch=64, share=rate, rate=rate, repetition=repetition, **row)), flush=True)


main()

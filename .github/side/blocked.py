"""Fast requests while many workers wait in slow handlers all the time. Arguments: binaries, repetitions, number of this runner."""
import json, socket, sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

# Placement, fast requests per second without and with a limit, and handlers that wait 100 ms each.
CASES = [("split", 36000, 16), ("split", 0, 16), ("one", 12000, 16), ("three", 36000, 32), ("three", 0, 32)]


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


def main():
    binaries, repetitions, runner = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    client, places = f"{binaries}/client", g.layouts()
    places["three"] = places["one"][::-1]
    for repetition in range(repetitions):
        for cell, (place, rate, count) in enumerate(CASES):
            for name in g.balanced(g.arms(place), runner * repetitions + repetition + cell):
                row = g.measure(client, f"{binaries}/{name} --wait-ms=100 --mixed", places[place], 64, 64, rate, total=(rate * 7 or 262144) // 64 * 64, watch=blocked_handlers(count))
                row["slow_requests"] = row.pop("trace")
                print(json.dumps(dict(kind="fixed" if rate else "free", server=name, place=f"{place}-blocked{count}", clients=64, batch=64, share=rate, rate=rate, repetition=repetition, **row)), flush=True)


main()

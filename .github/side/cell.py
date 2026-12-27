"""One server CPU, three client CPUs, near the capacity of the server: does the sweep by deadline change P99?
Two copies of each build in every order. Arguments: binaries, rounds, number of this runner."""
import itertools, json, statistics, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

NAMES = ["base", "same", "head", "twin"]
# Clients, and the share of the capacity of the base without a rate limit.
CELLS = [(256, 0.65), (256, 0.75), (256, 0.8), (256, 0.85), (64, 0.8), (1024, 0.8)]


def main():
    binaries, rounds, runner = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    client, place = f"{binaries}/client", g.layouts()["one"]
    print(json.dumps(dict(kind="place", server=place[0], client=place[1])), flush=True)
    capacity = {}
    for clients in dict.fromkeys(cell[0] for cell in CELLS):
        found = [g.measure(client, f"{binaries}/{name}", place, clients, 64, 0, total=131072)["rps"] for name in ("base", "head", "same", "twin", "head", "base")]
        capacity[clients] = statistics.median(found)
        print(json.dumps(dict(kind="capacity", clients=clients, rps=found)), flush=True)
    orders = list(itertools.permutations(NAMES))
    for round_ in range(rounds):
        for number, (clients, share) in enumerate(CELLS):
            # 24 orders. The step of 7 visits all of them before it repeats one.
            order = orders[(7 * (round_ + rounds * runner) + 5 * number) % len(orders)]
            for name in order:
                rate = int(capacity[clients] * share)
                row = g.measure(client, f"{binaries}/{name}", place, clients, 64, rate)
                print(json.dumps(dict(kind="fixed", server=name, place="one", clients=clients, batch=64, share=share, rate=rate,
                                      repetition=round_, position=order.index(name), **row)), flush=True)


main()

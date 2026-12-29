"""Does a server answer earlier if its threads ask Linux for the shortest time slice? The same binaries with and without that request.
Arguments: binaries, test servers, part, repetitions, number of this runner."""
import collections, json, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

SHORT = 100_000
SECONDS = 4
SERVERS = ["due", "due-short", "pace", "pace-short", "axum", "axum-short"]
# Clients, requests per connection, and requests per second, a share of the capacity of the slower server, or 0 for no limit.
CASES = [(256, 64, 12000), (64, 64, 0.4), (64, 64, 0.7), (1024, 64, 0.8), (256, 1, 0.6), (64, 64, 0), (1024, 64, 0), (256, 1, 0)]
NEAR = [(64, 64, 0.4), (64, 64, 0.7), (1024, 64, 0.7), (256, 1, 0.5), (64, 64, 0)]
SPINS = [(15, 0.4), (15, 0.7), (50, 0.4), (50, 0.7), (110, 0.4), (110, 0.7), (50, 0)]
plain = g.fresh


def fresh(command):
    """A name with "-short" means the same binary, started by the program that asks for a short time slice first."""
    path, *options = command.split()
    if not path.endswith("-short"):
        return plain(command)
    return [str(Path(path).parent / "short"), str(SHORT), *plain(" ".join([path.removesuffix("-short"), *options]))]


g.fresh = fresh


def neighbor(cpus):
    """On every CPU of the server another program that never sleeps. Returns how many CPUs these programs have used."""
    def start(_):
        processes = [subprocess.Popen(["taskset", "-c", cpu, "sh", "-c", "while :; do :; done"]) for cpu in cpus.split(",")]
        began, used = g.time.monotonic(), sum(g.cpu_seconds(process.pid) for process in processes)

        def end():
            share = (sum(g.cpu_seconds(process.pid) for process in processes) - used) / (g.time.monotonic() - began)
            for process in processes:
                process.kill()
                process.wait()
            return round(share, 3)
        return end
    return start


def check(folder, place):
    """The time slices of all threads of each server."""
    for server in SERVERS:
        process = subprocess.Popen(["taskset", "-c", place[0], *g.fresh(f"{folder}/{server}")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            port = int(process.stdout.readline().split()[1])
            g.load(f"{folder}/client", port, place[1], 64, 64, 8192)
            shown = subprocess.run([f"{folder}/short", "show", str(process.pid)], stdout=subprocess.PIPE, text=True, check=True).stdout
            print(json.dumps(dict(kind="slices", server=server, slices=collections.Counter(shown.splitlines()))), flush=True)
        finally:
            process.stdin.close()
            process.wait(timeout=60)


def main():
    binaries, echoes, part, repetitions, runner = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
    kind, _, where = part.rpartition("-")
    place = g.layouts()[where]
    watch, folder, cases, servers = None, binaries, [(part, "", *case) for case in CASES], SERVERS
    if kind == "near":
        watch, cases = neighbor(place[0]), [(part, "", *case) for case in NEAR]
    elif kind == "spin":
        # Axum has no such test server.
        folder, servers = echoes, SERVERS[:4]
        cases = [(f"{part}{spin}", f" --spin-us={spin} --spin-every=1", 64, 64, share) for spin, share in SPINS]
    else:
        check(folder, place)
    client, capacity = f"{folder}/client", {}
    for name, options, clients, batch, _ in cases:
        if (name, clients, batch) in capacity:
            continue
        rates = [statistics.median(g.measure(client, f"{folder}/{server}{options}", place, clients, batch, 0, total=65536 if not options else 32768, watch=watch)["rps"] for _ in range(3))
                 for server in ("due", "axum") if server in servers]
        capacity[name, clients, batch] = min(rates)
        print(json.dumps(dict(kind="capacity", place=name, clients=clients, batch=batch, rates=rates)), flush=True)
    for repetition in range(repetitions):
        for cell, (name, options, clients, batch, share) in enumerate(cases):
            rate = share if share > 1 else int(capacity[name, clients, batch] * share)
            # The client accepts at most 4,096 requests per connection slot.
            total = clients * batch * min(4096 // batch, max(2, round((rate or capacity[name, clients, batch]) * SECONDS / clients / batch)))
            for server in g.balanced(servers, runner * repetitions + repetition + cell):
                row = g.measure(client, f"{folder}/{server}{options}", place, clients, batch, rate, total=total, watch=watch)
                share_of_others = row.pop("trace", None)
                if share_of_others is not None:
                    row["neighbor_cpus"] = share_of_others
                print(json.dumps(dict(kind="fixed" if share else "free", server=server, place=name, clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)), flush=True)


main()

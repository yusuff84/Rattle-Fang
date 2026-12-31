#!/usr/bin/env python3
"""Compare the latency of two servers with clients that do not share an interpreter lock.

Each client is a process of its own. `closed` sends the next request after the answer. `paced` sends at fixed times and
measures from the due time, so a slow answer cannot hide the next one. Four arms, two for each build, take turns.
Usage: tail.py BASE HEAD OUTPUT"""

import json
import multiprocessing
from pathlib import Path
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import h2_pair as h
from calls import serve

# Name, client processes, requests together, waves per second of each client (0 is a closed loop), connections of each client.
CASES = (("closed, 1 client", 1, 1, 0, 128), ("closed, 2 clients", 2, 1, 0, 96), ("closed, 4 clients", 4, 1, 0, 64),
         ("closed, 2 clients, eight", 2, 8, 0, 96), ("paced, 4 x 500/s", 4, 1, 500, 24), ("paced, 4 x 1500/s", 4, 1, 1500, 64),
         ("paced, 2 x 200 waves/s of eight", 2, 8, 200, 96))
BLOCKS = 8


def client(port, together, rate, connections, gate, results):
    batches = [range(first, first + 2 * together, 2) for first in range(1, 2 * h.STREAMS, 2 * together)]
    requests = [(ids, b"".join(h.frame(h.HEADERS, h.END_STREAM | h.END_HEADERS, stream, h.HEALTH) for stream in ids)) for ids in batches]
    times = []
    gate.wait()
    for _ in range(connections):
        with h.Client(port) as peer:
            due = time.perf_counter_ns()
            for ids, request in requests:
                if rate:
                    due += 1_000_000_000 // rate
                    left = due - time.perf_counter_ns()
                    if left > 0:
                        time.sleep(left / 1e9)
                    # The timer of the client is not the server's latency: start at the due time or at the send, if that is on time.
                    start = time.perf_counter_ns() if left > 0 else due
                else:
                    start = time.perf_counter_ns()
                peer.sock.sendall(request)
                for _ in peer.responses(ids):
                    times.append(time.perf_counter_ns() - start)
            peer.finish()
    results.put(times)


def sample(binary, clients, together, rate, connections):
    server = serve([str(binary)])
    port = h.ready(server)
    load = h.Load(port)
    h.warm_up(load, 2)
    gate, results = multiprocessing.Barrier(clients + 1), multiprocessing.Queue()
    workers = [multiprocessing.Process(target=client, args=(port, together, rate, connections, gate, results)) for _ in range(clients)]
    for worker in workers:
        worker.start()
    ticks = lambda: h.cpu_ticks(Path(f"/proc/{server.pid}/stat").read_text())
    before = ticks()
    gate.wait()
    begin = time.perf_counter()
    times = sorted(value for _ in workers for value in results.get(timeout=60))
    wall, used = time.perf_counter() - begin, ticks() - before
    for worker in workers:
        worker.join()
    if h.stop(server) != 0 or load.errors or len(times) != clients * connections * h.STREAMS:
        raise SystemExit(f"invalid sample: {load.details} {len(times)}")
    at = lambda share: times[int(len(times) * share)] / 1000
    return dict(cpu_us=used * 10000 / len(times), rate=len(times) / wall, p50=at(.5), p95=at(.95), p99=at(.99), p999=at(.999))


def main():
    binaries = {"base": sys.argv[1], "head": sys.argv[2]}
    report = {}
    for name, *settings in CASES:
        rows = {arm: [] for arm in h.ARMS}
        for block in range(BLOCKS):
            for index in h.SQUARE[block % 4]:
                arm = h.ARMS[index]
                rows[arm].append(sample(binaries[arm.split("-")[0]], *settings))
        report[name] = rows
        print(f"\n## {name}", flush=True)
        for metric in rows["base-1"][0]:
            middle = lambda *arms: statistics.median(row[metric] for arm in arms for row in rows[arm])
            base, head = middle("base-1", "base-2"), middle("head-1", "head-2")
            wins = sum(statistics.median(rows[a][b][metric] for a in ("head-1", "head-2")) < statistics.median(rows[a][b][metric] for a in ("base-1", "base-2")) for b in range(BLOCKS))
            aa = [middle(f"{build}-2") / middle(f"{build}-1") - 1 for build in ("base", "head")]
            print(f"  {metric}: {base:.1f} -> {head:.1f} ({100 * (head / base - 1):+.1f}%), lower in {wins} of {BLOCKS} blocks, A/A {100 * aa[0]:+.1f}% {100 * aa[1]:+.1f}%", flush=True)
    (Path(sys.argv[3]) / "tail.json").write_text(json.dumps(report))


if __name__ == "__main__":
    main()

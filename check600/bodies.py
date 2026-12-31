#!/usr/bin/env python3
"""Compare two servers for bodies that /health does not cover. Each build runs twice in each block, in balanced order.

Records per request: latency to the end of a response and to its HEADERS, and server CPU. Usage: bodies.py BASE HEAD OUTPUT"""

import json
from pathlib import Path
import statistics
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import h2_pair as h
from calls import SIZES, request, serve

CASES = (("nobody", b"/nobody", 1), ("middle", b"/middle", 1), ("middle, eight", b"/middle", 8),
         ("larger", b"/larger", 1), ("larger, eight", b"/larger", 8))
ORDER = ((0, 1, 1, 0), (1, 0, 0, 1))
BLOCKS, THREADS, CONNECTIONS = 8, 2, 12


def work(port, path, together, ends, heads):
    for _ in range(CONNECTIONS):
        with h.Client(port) as client:
            for first in range(0, 32, together):
                left = {2 * (first + n) + 1: SIZES[path] for n in range(together)}
                start = time.perf_counter_ns()
                client.sock.sendall(request(list(left), path))
                while left:
                    kind, flags, stream, payload = client.frame()
                    now = time.perf_counter_ns() - start
                    if kind == h.HEADERS:
                        heads.append(now)
                    elif kind == h.DATA:
                        left[stream] -= len(payload)
                        client.sock.sendall(h.frame(h.WINDOW_UPDATE, 0, 0, len(payload).to_bytes(4, "big")))
                    elif kind != h.WINDOW_UPDATE:
                        raise h.Failure(f"frame {kind}")
                    if kind != h.WINDOW_UPDATE and flags & h.END_STREAM:
                        if left.pop(stream):
                            raise h.Failure("wrong length")
                        ends.append(now)
            client.finish()


def sample(binary, path, together):
    server = serve([str(binary)])
    port = h.ready(server)
    work(port, path, together, [], [])
    ends, heads = [], []
    ticks = lambda: h.cpu_ticks(Path(f"/proc/{server.pid}/stat").read_text())
    before = ticks()
    threads = [threading.Thread(target=work, args=(port, path, together, ends, heads)) for _ in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    used = ticks() - before
    memory = h.memory_kib(Path(f"/proc/{server.pid}/status").read_text())
    if h.stop(server) != 0 or len(ends) != THREADS * CONNECTIONS * 32 or len(heads) != len(ends):
        raise SystemExit(f"invalid sample: {len(ends)} responses, {len(heads)} headers")
    at = lambda values, share: sorted(values)[int(len(values) * share)] / 1000
    return dict(cpu_us=used * 10000 / len(ends), p50=at(ends, .5), p99=at(ends, .99), head_p50=at(heads, .5), head_p99=at(heads, .99),
                rss=memory["peak_rss_kib"])


def main():
    binaries, output = sys.argv[1:3], Path(sys.argv[3])
    report = {}
    for name, path, together in CASES:
        rows = ([], [])
        for block in range(BLOCKS):
            for build in ORDER[block % 2]:
                rows[build].append(sample(binaries[build], path, together))
        report[name] = rows
        print(f"\n## {name}")
        for metric in rows[0][0]:
            values = [[row[metric] for row in side] for side in rows]
            first, second = (statistics.median(side) for side in values)
            arms = [statistics.median(side[1::2]) / statistics.median(side[::2]) - 1 for side in values if statistics.median(side[::2])]
            print(f"  {metric}: {first:.1f} -> {second:.1f} ({100 * (second / first - 1):+.1f}%), A/A " + ", ".join(f"{100 * arm:+.1f}%" for arm in arms))
    (output / "bodies.json").write_text(json.dumps(report))


if __name__ == "__main__":
    main()

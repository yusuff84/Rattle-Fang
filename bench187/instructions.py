#!/usr/bin/env python3
"""Instructions and allocator calls per request for each head, with the parsers of tools/hot-path.

usage: instructions.py LOADER OUTPUT NAME=SERVER...
"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools/hot-path"))
import hot_path
from heads import COUNTS, fields

LOW, HIGH = 300, 1300


def request(connection, name):
    count = int(name)
    connection.sendall(b"GET /plaintext HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n" + fields(count)
                       + b"Connection: keep-alive\r\n\r\n")
    data = b""
    while not data.endswith(b"Hello, World!"):
        part = connection.recv(4096)
        assert part, data
        data += part
    assert data.startswith(b"HTTP/1.1 200 "), data


hot_path.request = request


def profile(job):
    arm, server, loader, output, count = job
    found = []
    for requests in (LOW, HIGH):
        file = output / f"{arm}-{count}-{requests}.callgrind"
        hot_path.emulate(server, loader, str(count), requests, file)
        found.append(hot_path.parse_counts(file.read_text(errors="replace")))
    (before, calls_before), (after, calls_after) = found
    functions, calls = {}, {}
    for (function, address), n in after.items():
        functions[function] = functions.get(function, 0) + (n - before.get((function, address), 0)) / (HIGH - LOW)
    for edge, n in calls_after.items():
        calls[edge] = (n - calls_before.get(edge, 0)) / (HIGH - LOW)
    return arm, count, functions, calls


def main():
    loader, output = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    output.mkdir(parents=True, exist_ok=True)
    arms = dict(item.split("=") for item in sys.argv[3:])
    jobs = [(arm, Path(server).resolve(), loader, output, count) for arm, server in arms.items() for count in COUNTS]
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(profile, jobs))
    record = {}
    print("### Instructions per request\n\n| Fields | Server | Instructions |\n| ---: | --- | ---: |")
    for arm, count, functions, calls in sorted(results, key=lambda r: r[1]):
        print(f"| {count} | {arm} | {sum(functions.values()):,.0f} |")
        record[f"{arm}-{count}"] = {"functions": functions, "calls": {f"{a} -> {b}": n for (a, b), n in calls.items() if abs(n) >= 0.1}}
    (output / "instructions.json").write_text(json.dumps(record))
    for arm, count, functions, calls in results:
        into = {}
        for (_, callee), n in calls.items():
            into[callee] = into.get(callee, 0) + n
        print(f"\n<details><summary>{arm}, {count} fields</summary>\n\n| Function | Instructions | Calls |\n| --- | ---: | ---: |")
        for name, n in sorted(functions.items(), key=lambda item: -item[1])[:30]:
            print(f"| `{hot_path.plain(name)}` | {n:,.0f} | {into.get(name, 0):.1f} |")
        print("\n</details>")


main()

#!/usr/bin/env python3
"""Compare the cost of `query_u64` and `multipart` in two builds of one server. README.md states the decision rule."""
import json
import re
import socket
import statistics
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools" / "hot-path"))
import hot_path

LOW, HIGH, PER_CONNECTION, REPETITIONS = 100, 500, 100, 3
ROUNDS = 12
MIB = 1024 * 1024
LARGE = 32 * MIB
RSS_THRESHOLD = 0.01
OPERATIONS = ("allocate", "allocate_zeroed", "reallocate", "deallocate")


def get(path, answer):
    return b"GET %s HTTP/1.1\r\nHost: localhost\r\n\r\n" % path, answer


def post(path, size, is_file, answer):
    name = b'form-data; name="a"' + (b'; filename="f"' if is_file else b"")
    data = b"b" + b"m" * (size - 2) + b"e"
    body = b"--limit\r\nContent-Disposition: " + name + b"\r\n\r\n" + data + b"\r\n--limit--\r\n"
    head = (b"POST %s HTTP/1.1\r\nHost: localhost\r\nContent-Type: multipart/form-data; boundary=limit\r\n"
            b"Content-Length: %d\r\n\r\n" % (path, len(body)))
    return head + body, answer


def accepted(size):
    return b"%d %d %d" % (size, ord("b"), ord("e"))


# `plain` calls neither function, so it shows how much two builds differ by themselves.
CASES = {
    "plain (control)": get(b"/plain", b"plain"),
    "query, 1 pair": get(b"/number?offset=3", b"3"),
    "query, 32 pairs": get(b"/number?offset=3" + b"&x=y" * 31, b"3"),
    "field at its limit, 1,024 bytes": post(b"/small", 1024, False, accepted(1024)),
    "field one byte above": post(b"/small", 1025, False, b"limit"),
    "file at its limit, 65,536 bytes": post(b"/small", 65536, True, accepted(65536)),
    "file one byte above": post(b"/small", 65537, True, b"limit"),
}
UPLOADS = {
    "file at its limit, 32 MiB": post(b"/upload", LARGE, True, accepted(LARGE)),
    "file one byte above 32 MiB": post(b"/upload", LARGE + 1, True, b"limit"),
    "accepted file, 20 MiB": post(b"/upload", 20 * MIB, True, accepted(20 * MIB)),
}


def exchange(connection, case):
    message, answer = case
    connection.sendall(message)
    data = b""
    while b"\r\n\r\n" not in data:
        data += receive(connection, data)
    head, body = data.split(b"\r\n\r\n", 1)
    length = re.search(rb"\r\nContent-Length: (\d+)(?:\r\n|$)", head)
    if not head.startswith(b"HTTP/1.1 200 OK\r\n") or length is None:
        raise RuntimeError(f"unexpected response {data!r}")
    while len(body) < int(length.group(1)):
        body += receive(connection, body)
    if body != answer:
        raise RuntimeError(f"expected {answer!r}, got {body!r}")


def receive(connection, before):
    part = connection.recv(4096)
    if not part:
        raise RuntimeError(f"connection closed after {before!r}")
    return part


def serve(command, work):
    """Start the server, run `work(port, process)` and require a clean end."""
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        ready = process.stdout.readline().split()
        if len(ready) != 2 or ready[0] != b"READY":
            raise RuntimeError(f"the server did not start: {ready!r}")
        result = work(int(ready[1]), process)
        process.stdin.close()
        if process.wait(timeout=120) != 0:
            raise RuntimeError(process.stderr.read().decode(errors="replace"))
        return result
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def profile(binary, loader, case, requests, output):
    def work(port, _):
        for start in range(0, requests, PER_CONNECTION):
            with socket.create_connection(("127.0.0.1", port), timeout=120) as connection:
                for _ in range(min(PER_CONNECTION, requests - start)):
                    exchange(connection, case)

    serve(["valgrind", "--tool=callgrind", "--dump-instr=yes", f"--callgrind-out-file={output}",
           str(loader), str(binary), "input_probe"], work)
    text = output.read_text(errors="replace")
    output.unlink()
    return hot_path.parse_counts(text)


def heap_calls(low, high, requests):
    """Calls per request that enter the heap from outside it, per plain function name."""
    totals = {}
    for (caller, callee), count in high.items():
        if callee.startswith("heap::") and not caller.startswith("heap::"):
            name = hot_path.plain(callee)
            totals[name] = totals.get(name, 0) + (count - low.get((caller, callee), 0)) / requests
    return {name: count for name, count in totals.items() if count}


def count(binary, loader, case, output):
    low, high = (profile(binary, loader, case, requests, output / "profile") for requests in (LOW, HIGH))
    calls = heap_calls(low[1], high[1], HIGH - LOW)
    by_operation = {operation: sum(value for name, value in calls.items() if name.rsplit("::", 1)[-1] == operation)
                    for operation in OPERATIONS}
    return {"instructions": hot_path.ordinary(low, high, HIGH - LOW, {})["instructions"],
            "allocator calls": sum(by_operation.values()), "operations": by_operation, "heap functions": calls}


def peak(binary, case):
    def work(port, process):
        with socket.create_connection(("127.0.0.1", port), timeout=120) as connection:
            before = high_water(process.pid)
            exchange(connection, case)
            return {"before_kib": before, "after_kib": high_water(process.pid)}

    return serve([str(binary)], work)


def high_water(pid):
    return int(re.search(r"^VmHWM:\s+(\d+) kB$", Path(f"/proc/{pid}/status").read_text(), re.MULTILINE).group(1))


def verdict(before, after, floor):
    """Apply the rule: every value on one side, and medians that differ by more than `floor`."""
    difference = statistics.median(after) - statistics.median(before)
    if abs(difference) > floor and max(after) < min(before):
        return "less"
    if abs(difference) > floor and min(after) > max(before):
        return "more"
    return "no difference shown"


def report(result):
    lines = ["## Cost of request fields, base and head", "", "Per request, median of the repetitions.", "",
             "| Case | Metric | Base | Head | Difference | Head uses |", "| --- | --- | ---: | ---: | ---: | --- |"]
    control = result["counts"]["plain (control)"]
    for metric in ("allocator calls", "instructions"):
        values = {name: [one[metric] for one in control[name]] for name in ("base", "head")}
        floor = max(values["base"] + values["head"]) - min(values["base"] + values["head"])
        for case, builds in result["counts"].items():
            base, head = ([one[metric] for one in builds[name]] for name in ("base", "head"))
            lines.append(row(case, metric, base, head, "control" if builds is control else verdict(base, head, floor), 1))
    for case, builds in result["peaks"].items():
        base, again, head = ([one["after_kib"] for one in builds[name]] for name in ("base", "base again", "head"))
        least = RSS_THRESHOLD * statistics.median(base)
        floor = max(abs(statistics.median(base) - statistics.median(again)), least)
        lines.append(row(case, "peak RSS, MiB, A/A", base, again, verdict(base, again, least), 1024))
        lines.append(row(case, "peak RSS, MiB", base + again, head, verdict(base + again, head, floor), 1024))
    return "\n".join(lines) + "\n"


def row(case, metric, base, head, answer, unit):
    a, b = statistics.median(base) / unit, statistics.median(head) / unit
    share = f" ({(b - a) / a:+.1%})" if a else ""
    return f"| {case} | {metric} | {a:,.2f} | {b:,.2f} | {b - a:+,.2f}{share} | {answer} |"


def main():
    base, head, loader, output = (Path(argument).resolve() for argument in sys.argv[1:5])
    again = output / "base-again"
    again.write_bytes(base.read_bytes())
    again.chmod(0o755)
    result = {"counts": {case: {"base": [], "head": []} for case in CASES},
              "peaks": {case: {"base": [], "base again": [], "head": []} for case in UPLOADS}}

    def save():
        (output / "result.json").write_text(json.dumps(result, indent=1) + "\n")

    # Each round starts with another build, so none is always first.
    order = [("base", base), ("head", head), ("base again", again)]
    for turn in range(ROUNDS):
        for case, message in UPLOADS.items():
            for name, binary in order[turn % 3:] + order[:turn % 3]:
                result["peaks"][case][name].append(peak(binary, message))
        save()
    for repetition in range(REPETITIONS):
        for case, message in CASES.items():
            builds = [("base", base), ("head", head)]
            for name, binary in builds if repetition % 2 == 0 else builds[::-1]:
                result["counts"][case][name].append(count(binary, loader, message, output))
        save()
    (output / "summary.md").write_text(report(result))


if __name__ == "__main__":
    main()

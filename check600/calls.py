#!/usr/bin/env python3
"""Count the system calls of the HTTP/2 server per request, by thread role and by result.

`strace` gives the exact order for one stream at a time. `bpftrace` counts the same calls under load with little effect
on the timing, for the server and for the client. Usage: calls.py BIN_DIR OUTPUT NAME..."""

from collections import Counter
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))
import h2_pair as h

SIZES = {b"/health": 2, b"/middle": 4096, b"/larger": 40000, b"/nobody": 0}
LINE = re.compile(r"^(\d+)\s+[\d.]+ (?:<\.\.\. )?(\w+)(?:\(| resumed>)(.*)$")


def block(path):
    return b"\x82\x86\x04" + bytes([len(path)]) + path + b"\x01\x09localhost"


def request(ids, path):
    return b"".join(h.frame(h.HEADERS, h.END_STREAM | h.END_HEADERS, stream, block(path)) for stream in ids)


def answers(client, ids, path):
    """Read whole responses and give credit back, so that the window never limits. Returns the receive calls."""
    left = {stream: SIZES[path] for stream in ids}
    done = 0
    while left:
        kind, flags, stream, payload = client.frame()
        if kind == h.WINDOW_UPDATE:
            continue
        if kind not in (h.DATA, h.HEADERS) or stream not in left:
            raise h.Failure(f"frame {kind} on stream {stream}")
        if kind == h.DATA:
            left[stream] -= len(payload)
            done += len(payload)
        if flags & h.END_STREAM:
            if left.pop(stream):
                raise h.Failure("wrong length")
    if done > 1000:
        client.sock.sendall(h.frame(h.WINDOW_UPDATE, 0, 0, done.to_bytes(4, "big")))


def drive(port, connections, streams, together, path):
    count = 0
    for _ in range(connections):
        with h.Client(port) as client:
            for first in range(0, streams, together):
                ids = [2 * (first + n) + 1 for n in range(together)]
                client.sock.sendall(request(ids, path))
                answers(client, ids, path)
                count += together
            client.finish()
    return count


def serve(command):
    return subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)


def traced(binary, log, streams, together, path):
    server = serve(["strace", "-f", "-ttt", "-s", "0", "-o", str(log), str(binary)])
    port = h.ready(server)
    drive(port, 1, streams, together, path)
    h.stop(server)
    owner, calls = None, []
    pending = {}
    for line in log.read_text().splitlines():
        found = LINE.match(line)
        if not found:
            continue
        thread, name, rest = found.groups()
        if "<unfinished" in rest:
            pending[thread, name] = rest
            continue
        result = rest.rsplit(" = ", 1)[-1].split(" (")[0]
        calls.append((thread, name, result, rest))
        if name in ("accept", "accept4") and not result.startswith("-1"):
            owner = thread
    counted = Counter()
    for thread, name, result, _ in calls:
        role = "owner" if thread == owner else "worker"
        kind = "none" if result.startswith("-1") or result == "0" and name.startswith("epoll_") and "wait" in name else "ok"
        counted[f"{role} {name} {kind}"] += 1
    order = [f"{name} {result}" for thread, name, result, _ in calls if thread == owner]
    return counted, order


def strace_case(binary, output, name, together, path):
    few, many = 8, 32
    rows = []
    for repeat in range(3):
        low, _ = traced(binary, output / f"{name}.strace", few, together, path)
        high, order = traced(binary, output / f"{name}.strace", many, together, path)
        rows.append({key: (high[key] - low[key]) / (many - few) for key in sorted(high | low)})
    middle = {key: sorted(row.get(key, 0) for row in rows)[1] for key in sorted(set().union(*rows))}
    return dict(per_request=middle, rows=rows, tail=order[-120:-40])


PROGRAM = """
BEGIN { printf("ATTACHED\\n"); }
tracepoint:raw_syscalls:sys_exit /pid == SERVER/ { @server[tid, args->id, args->ret < 0 ? -1 : (args->ret == 0 ? 0 : 1)] = count(); }
tracepoint:raw_syscalls:sys_exit /pid == CLIENT/ { @client[args->id, args->ret < 0 ? -1 : (args->ret == 0 ? 0 : 1)] = count(); }
"""
NAMES = {0: "read", 1: "write", 44: "sendto", 45: "recvfrom", 202: "futex", 228: "clock_gettime", 232: "epoll_wait",
         233: "epoll_ctl", 281: "epoll_pwait", 288: "accept4", 441: "epoll_pwait2", 48: "shutdown", 3: "close", 46: "sendmsg", 7: "poll", 271: "ppoll"}


def loaded(binary, connections, together, path):
    """One client connection after another, without a tracer on the calls themselves."""
    server = serve([str(binary)])
    port = h.ready(server)
    drive(port, 4, 32, together, path)
    program = PROGRAM.replace("SERVER", str(server.pid)).replace("CLIENT", str(os.getpid()))
    probe = subprocess.Popen(["sudo", "bpftrace", "-f", "json", "-e", program], stdout=subprocess.PIPE, text=True)
    while "ATTACHED" not in (line := probe.stdout.readline()):
        if not line:
            raise RuntimeError("bpftrace ended")
    count = drive(port, connections, 32, together, path)
    subprocess.run(["sudo", "pkill", "-INT", "-x", "bpftrace"], check=True)
    text, _ = probe.communicate(timeout=30)
    h.stop(server)
    maps = {}
    for line in text.splitlines():
        if line.startswith("{"):
            row = json.loads(line)
            if row.get("type") == "map":
                maps.update(row["data"])
    server_calls = {}
    threads = Counter()
    for key, value in maps.get("@server", {}).items():
        tid, number, sign = key.split(",")
        threads[tid] += value if int(number) in (232, 281, 441) else 0
    owner = threads.most_common(1)[0][0]
    for key, value in maps.get("@server", {}).items():
        tid, number, sign = key.split(",")
        label = f"{'owner' if tid == owner else 'worker'} {NAMES.get(int(number), number)} {sign}"
        server_calls[label] = server_calls.get(label, 0) + value / count
    client_calls = {f"{NAMES.get(int(k.split(',')[0]), k.split(',')[0])} {k.split(',')[1]}": v / count for k, v in maps.get("@client", {}).items()}
    return dict(requests=count, server=dict(sorted(server_calls.items())), client=dict(sorted(client_calls.items())))


def main():
    binaries, output, names = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:]
    output.mkdir(exist_ok=True)
    report = {}
    for name in names:
        report[name] = {}
        for label, together, path in (("one", 1, b"/health"), ("eight", 8, b"/health"), ("larger", 1, b"/larger")):
            row = dict(strace=strace_case(binaries / name, output, f"{name}-{label}", together, path))
            try:
                row["loaded"] = loaded(binaries / name, 100, together, path)
            except Exception as error:
                row["loaded"] = dict(error=repr(error))
            report[name][label] = row
            show = row["strace"]["per_request"]
            print(f"\n## {name} {label}\nstrace per request, owner total {sum(v for k, v in show.items() if k.startswith('owner')):.2f}")
            for key, value in show.items():
                if abs(value) > 0.01:
                    print(f"  {key}: {value:.2f}")
            print("under load:", json.dumps(row["loaded"], indent=1))
    (output / "calls.json").write_text(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()

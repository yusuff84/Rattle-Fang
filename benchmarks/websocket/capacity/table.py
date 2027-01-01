#!/usr/bin/env python3
"""Compare Fang servers with and without a descriptor table that is enlarged at start: first bursts, start time, memory and descriptors."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import statistics
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from upgrade import reduce, run, sample, traced  # noqa: E402

ARMS = ("base", "same", "table")  # same is a second copy of base: the A/A control.
CLIENTS = ("ordinary", "enlarged")
PROTOCOLS = {"upgrade": (), "http": ("-http",)}
FIXTURES = ("websocket", "single")  # The process has two threads or one when the server starts.
GROUP = 16      # Servers that share one memory group.
LIMITS = (16, 64, 100, 256, 1024)
COPY = re.compile(r"fcntl\((\d+), F_DUPFD_CLOEXEC, (\d+)\)\s+= (-?\d+).*<([\d.]+)>")


def ask(port):
    """Return after one complete answer."""
    with socket.create_connection(("127.0.0.1", port), 5) as peer:
        peer.sendall(b"GET /health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
        answer = b""
        while part := peer.recv(4096):
            answer += part
    if not answer.startswith(b"HTTP/1.1 200 ") or not answer.endswith(b"\r\n\r\nok"):
        raise RuntimeError("wrong answer")


def status(pid):
    text = Path(f"/proc/{pid}/status").read_text()
    return {name: int(re.search(rf"^{name}:\s+(\d+)", text, re.M)[1]) for name in ("FDSize", "VmRSS", "Threads")}


class Server:
    def __init__(self, command, log=None):
        self.start = time.perf_counter()
        self.process = subprocess.Popen(list(map(str, command)), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log or subprocess.DEVNULL)
        line = self.process.stdout.readline()
        self.ready = time.perf_counter() - self.start
        if not line.startswith(b"READY "):
            self.end()
            raise RuntimeError(f"not ready: {line!r}")
        self.port = int(line.split()[1])

    def end(self):
        self.process.kill()
        self.process.wait()
        self.process.stdin.close()
        self.process.stdout.close()


def starts(servers, repetitions):
    rows = []
    for repetition in range(repetitions):
        for fixture in FIXTURES:
            turn = repetition % len(ARMS)
            order = ARMS[turn:] + ARMS[:turn]
            for arm in order[::-1] if repetition % 2 else order:
                server = Server([servers[fixture, arm]])
                try:
                    ask(server.port)
                    answer = time.perf_counter() - server.start
                    rows.append({"fixture": fixture, "arm": arm, "repetition": repetition, "ready_ms": server.ready * 1e3,
                                 "answer_ms": answer * 1e3, **status(server.process.pid)})
                finally:
                    server.end()
    return rows


def memory(servers, repetitions):
    """Start GROUP servers in one memory group, and read what the kernel charges to it for each of them."""
    rows = []
    for repetition in range(repetitions):
        for arm in ARMS[::-1] if repetition % 2 else ARMS:
            group = Path(f"/sys/fs/cgroup/table-{repetition}-{arm}")
            subprocess.run(["sudo", "-n", "mkdir", group], check=True)
            members = []
            try:
                join = f'echo $$ | sudo -n tee {group}/cgroup.procs >/dev/null; exec "$@"'
                for _ in range(GROUP):
                    members.append(Server(["bash", "-c", join, "-", servers["websocket", arm]]))
                for member in members:
                    ask(member.port)
                time.sleep(1)
                found = dict(line.split() for line in (group / "memory.stat").read_text().splitlines())
                resident = [status(member.process.pid) for member in members]
                rows.append({"arm": arm, "repetition": repetition, **{f"{name}_kib": int(found[name]) / 1024 / GROUP for name in ("kernel", "slab", "anon")},
                             "rss_kib": statistics.mean(row["VmRSS"] for row in resident), "table": resident[0]["FDSize"]})
            finally:
                for member in members:
                    member.end()
                time.sleep(0.2)
                subprocess.run(["sudo", "-n", "rmdir", group], check=False)
    return rows


def descriptors(pid):
    """Return the target and the close-on-exec flag of every open descriptor."""
    found = []
    for entry in sorted(Path(f"/proc/{pid}/fd").iterdir(), key=lambda path: int(path.name)):
        flags = int(re.search(r"^flags:\s+(\d+)", Path(f"/proc/{pid}/fdinfo/{entry.name}").read_text(), re.M)[1], 8)
        found.append([int(entry.name), re.sub(r"\d{3,}", "N", os.readlink(entry)), bool(flags & 0o2000000)])
    return found


def checks(servers, output):
    """Open descriptors, low limits, and the calls of the start."""
    report, problems = {"open": {}, "limits": [], "copies": []}, []
    for arm in ("base", "table"):
        server = Server([servers["websocket", arm]])
        try:
            ask(server.port)
            time.sleep(0.2)
            report["open"][arm] = descriptors(server.process.pid)
        finally:
            server.end()
        for limit in LIMITS:
            server = Server(["bash", "-c", f'ulimit -Sn {limit}; exec "$@"', "-", servers["websocket", arm]])
            try:
                for _ in range(3):
                    ask(server.port)
                soft = int(re.search(r"^Max open files\s+(\d+)", Path(f"/proc/{server.process.pid}/limits").read_text(), re.M)[1])
                report["limits"].append({"arm": arm, "limit": limit, "table": status(server.process.pid)["FDSize"]})
                if soft != limit:
                    problems.append(f"{arm} changed its limit from {limit} to {soft}")
            finally:
                server.end()
    if report["open"]["base"] != report["open"]["table"]:
        problems.append("the servers hold different descriptors")
    for fixture in FIXTURES:
        for number in range(5):
            log = output / f"strace-{fixture}-{number}.txt"
            server = Server(["strace", "-f", "-T", "-o", log, "-e", "trace=prlimit64,fcntl,close,clone3,clone,listen", servers[fixture, "table"]])
            try:
                ask(server.port)
            finally:
                subprocess.run(["pkill", "-KILL", "-P", str(server.process.pid)], check=False)
                server.end()
            lines = log.read_text().splitlines()
            copies = [(index, match) for index, line in enumerate(lines) if (match := COPY.search(line))]
            if len(copies) != 1:
                problems.append(f"{log.name}: {len(copies)} copies")
                continue
            index, match = copies[0]
            closed = re.search(rf"close\({match[3]}\)\s+= 0", lines[index + 1] if index + 1 < len(lines) else "")
            clones = sum("clone" in line and "= " in line for line in lines[:index])
            report["copies"].append({"fixture": fixture, "asked": int(match[2]), "got": int(match[3]), "ms": float(match[4]) * 1e3,
                                     "threads_before": 1 + clones, "closed_next": bool(closed)})
            if not closed or clones != (fixture == "websocket"):
                problems.append(f"{log.name}: closed {bool(closed)}, {clones} threads before the copy")
    return report, problems


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("base", "same", "table", "client", "presize", "output"):
        parser.add_argument("--" + name, type=Path, required=True)  # The first three are directories with both fixtures.
    parser.add_argument("--repetitions", type=int, default=8)
    parser.add_argument("--traces", type=int, default=1)
    parser.add_argument("--starts", type=int, default=60)
    parser.add_argument("--groups", type=int, default=6)
    options = parser.parse_args()
    servers = {(fixture, arm): (getattr(options, arm) / f"{fixture}_server").resolve() for fixture in FIXTURES for arm in ARMS}
    options.output.mkdir(parents=True)
    output = options.output.resolve()
    # The traces tell the processes apart by the names of their programs.
    names = output / "bin"
    names.mkdir()
    for arm in ARMS:
        (names / arm).symlink_to(servers["websocket", arm])
    binaries = {**{arm: names / arm for arm in ARMS}, "client": options.client.resolve(), "presize": options.presize.resolve()}
    policy = run.placement(sorted(os.sched_getaffinity(0)))
    data = {"metadata": {
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "cpu_model": next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines() if line.startswith("model name")),
        "kernel": os.uname().release, "repetitions": options.repetitions,
        "binaries_sha256": {**{f"{fixture}-{arm}": hashlib.sha256(path.read_bytes()).hexdigest() for (fixture, arm), path in servers.items()},
                            "client": hashlib.sha256(binaries["client"].read_bytes()).hexdigest()}},
        "failures": [], "rows": [], "traces": [], "starts": [], "memory": [], "checks": {}}
    failures = data["failures"]

    def guarded(name, work):
        try:
            return work()
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
            failures.append(f"{name}: {type(error).__name__} {error}")
            print(failures[-1], flush=True)
            return None

    def save():
        (output / "rows.json").write_text(json.dumps(data) + "\n")

    checked = guarded("checks", lambda: checks(servers, output))
    if checked:
        data["checks"], problems = checked
        failures.extend(problems)
    data["starts"] = guarded("starts", lambda: starts(servers, options.starts)) or []
    data["memory"] = guarded("memory", lambda: memory(servers, options.groups)) or []
    save()
    cells = [(arm, client, protocol) for client in CLIENTS for protocol in PROTOCOLS for arm in ARMS]
    with (output / "bursts.jsonl").open("w") as raw:
        for repetition in range(options.repetitions):
            for budget, (server_cpus, client_cpus) in policy.items():
                for sessions in run.CLIENTS:
                    turn = (repetition * 5 + run.CLIENTS.index(sessions)) % len(cells)
                    order = cells[turn:] + cells[:turn]
                    for arm, client, protocol in order[::-1] if repetition % 2 else order:
                        name = f"{protocol}-{budget}-{sessions}-{client}-{repetition}-{arm}"
                        identity = {"protocol": protocol, "budget": budget, "sessions": sessions, "client": client, "arm": arm, "repetition": repetition}
                        report = guarded(name, lambda: sample(arm, "client" if client == "enlarged" else "neither", sessions, server_cpus, client_cpus,
                                                              binaries, output / name, PROTOCOLS[protocol]))
                        for number, burst in enumerate(report["Bursts"] if report else ()):
                            raw.write(json.dumps({**identity, "burst": number, **burst}) + "\n")
                            data["rows"].append({**identity, "burst": number, **reduce(burst, server_cpus, client_cpus)})
            save()
    for repetition in range(options.traces):
        for budget, (server_cpus, client_cpus) in policy.items():
            for sessions in run.CLIENTS:
                for protocol, extra in PROTOCOLS.items():
                    for arm in ("base", "table"):
                        name = f"traced-{protocol}-{budget}-{sessions}-{repetition}-{arm}"
                        for row in guarded(name, lambda: traced(arm, "client", sessions, server_cpus, client_cpus, binaries, output / name, extra)) or ():
                            data["traces"].append({"protocol": protocol, "budget": budget, "sessions": sessions, "arm": arm, "repetition": repetition, **row})
        save()
    text = summary(data)
    print(text)
    (output / "summary.md").write_text(text)
    return 1 if failures else 0


def table(lines, title, columns, rows):
    lines += ["", "## " + title, "", "| " + " | ".join(columns) + " |", "|" + " --- |" * len(columns)]
    lines += ["| " + " | ".join(f"{value:.2f}" if isinstance(value, float) else str(value) for value in row) + " |" for row in rows]


def grouped(rows, *keys):
    cells = {}
    for row in rows:
        cells.setdefault(tuple(row[key] for key in keys), []).append(row)
    return cells


def summary(data):
    metadata = data["metadata"]
    lines = ["# Descriptor table at the start of the server", "", f"{metadata['cpu_model']}, kernel {metadata['kernel']}, {metadata['repetitions']} process pairs a cell."]

    def median(rows, key):
        return float(statistics.median(row[key] for row in rows))

    found = grouped([{**row, "phase": "later" if row["burst"] else "first"} for row in data["rows"]], "phase", "client", "protocol", "budget", "sessions", "arm")
    places = list(dict.fromkeys(key[:-1] for key in found))
    rows = []
    for place in sorted(places):
        arms = [found.get((*place, arm)) for arm in ARMS]
        if all(arms):
            values = [[median(arm, key) for arm in arms] for key in ("total_p99", "total_p50", "rate")]
            rows.append([*place, *(value for part in values for value in part), *(f"{100 * (part[index] / part[0] - 1):+.0f}%" for part in values for index in (1, 2)),
                         median(arms[2], "client_cpu"), int(median(arms[0], "server_table_before")), int(median(arms[2], "server_table_before")), int(median(arms[2], "server_table_after"))])
    table(lines, "Bursts, medians", ["burst", "client", "protocol", "CPUs", "sessions", *(f"{key} {arm}" for key in ("P99 µs", "P50 µs", "rate") for arm in ARMS),
                                     *(f"{key} {arm}" for key in ("P99", "P50", "rate") for arm in ("A/A", "table")), "client CPU", "table: base", "table before", "table after"], rows)
    table(lines, "Start", ["process", "server", "READY ms", "first answer ms", "table", "RSS KiB"],
          [[*key, *(median(part, name) for name in ("ready_ms", "answer_ms", "FDSize", "VmRSS"))] for key, part in sorted(grouped(data["starts"], "fixture", "arm").items())])
    columns = ("kernel_kib", "slab_kib", "anon_kib", "rss_kib", "table")
    table(lines, "Memory for each server", ["server", *columns], [[*key, *(median(part, name) for name in columns)] for key, part in sorted(grouped(data["memory"], "arm").items())])
    columns = ("server_graces", "server_grace_ms", "client_graces", "slow", "slow_accept_queue", "total_p99")
    traces = grouped([row for row in data["traces"] if row["burst"] == 0], "protocol", "budget", "sessions", "arm")
    table(lines, "Grace periods in the first burst, enlarged client", ["protocol", "CPUs", "sessions", "server", *columns],
          [[*key, *(float(statistics.median(values)) if (values := [row[name] for row in part if row[name] is not None]) else "n/a" for name in columns)] for key, part in sorted(traces.items())])
    lines += ["", "## Checks", "", "```", *(f"{name}: {json.dumps(value)}" for name, value in data["checks"].items()), "```", "", *(f"Failed: {failure}" for failure in data["failures"])]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())

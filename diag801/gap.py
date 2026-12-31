#!/usr/bin/env python3
"""Compare Fang with Keratine, and each with a copy of itself, in one balanced order on one host."""
import argparse, json, math, os, shutil, statistics, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))
import controlled  # noqa: E402
import run  # noqa: E402

PER_CLIENT = 4096  # The most that the client accepts.
CLIENTS = (1, 16, 256, 1024)
MODES = ("keep-alive", "new-tcp")
METRICS = ("requests_per_second", "p50_ms", "p95_ms", "p99_ms", "p99.9_ms", "server_cpu_us", "client_cpu_us", "switches", "rss_mib")


def windows(clients, mode):
    """Windows per sample and requests per client in each."""
    if clients == 1:
        return (4 if mode == "new-tcp" else 8), PER_CLIENT
    return (4, 16384 // clients) if mode == "new-tcp" else (4, 32768 // clients)


def scheduled_ns(pid):
    """CPU time of all threads. The servers keep a fixed set of threads."""
    return sum(int(path.read_text().split()[0]) for path in Path(f"/proc/{pid}/task").glob("*/schedstat"))


def backlog(port):
    row = subprocess.run(["ss", "-Hltn", f"sport = :{port}"], capture_output=True, text=True, check=True).stdout.split()
    return int(row[2])


def load(client, port, workload, clients, per_client, batch):
    done = subprocess.run([client, "-port", str(port), "-workload", workload, "-clients", str(clients),
                           "-requests", str(per_client), "-batch", str(batch)], capture_output=True, text=True, timeout=120)
    raw = json.loads(done.stdout)
    if done.returncode or raw["errors"] or len(raw["latency_ns"]) != clients * per_client \
            or raw["connections"] != clients * math.ceil(per_client / batch):
        raise RuntimeError(f"failed load: exit {done.returncode}, {raw['errors'][:3]}, {done.stderr[:300]}")
    return raw


def sample(binary, client, workload, mode, clients, log):
    batch = 16 if mode == "keep-alive" else 1
    count, per_client = windows(clients, mode)
    with log.open("w+") as out:
        server = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT)
        try:
            port = run.await_port(server, log)
            load(client, port, workload, 1, 1, 1)
            load(client, port, workload, clients, max(4, 2048 // clients), batch)
            queue = backlog(port)
            if queue != 4096:
                raise RuntimeError(f"listener backlog is {queue}")
            times, elapsed, rates = [], 0, []
            switches, cpu, own = run.context_switches(server.pid)["value"], scheduled_ns(server.pid), run.children_cpu_seconds()
            for _ in range(count):
                raw = load(client, port, workload, clients, per_client, batch)
                times += raw["latency_ns"]
                elapsed += raw["elapsed_ns"]
                rates.append(len(raw["latency_ns"]) * 1e9 / raw["elapsed_ns"])
            cpu, own = scheduled_ns(server.pid) - cpu, run.children_cpu_seconds() - own
            switches = run.context_switches(server.pid)["value"] - switches
            rss = run.peak_rss(server.pid)["value"] / 2**20
        finally:
            server.stdin.close()
            try:
                code = server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
                raise RuntimeError("the server did not stop")
    if code:
        raise RuntimeError(f"the server ended with {code}")
    times.sort()
    n = len(times)
    at = lambda p: times[math.ceil(n * p / 100) - 1] / 1e6
    return {"requests": n, "windows": rates, "requests_per_second": n * 1e9 / elapsed, "p50_ms": at(50), "p95_ms": at(95),
            "p99_ms": at(99), "p99.9_ms": at(99.9), "server_cpu_us": cpu / 1e3 / n, "client_cpu_us": own * 1e6 / n,
            "switches": switches / n, "rss_mib": rss, "tracked": run.connection_tracking()}


def estimate(logs):
    mean = statistics.mean(logs)
    if len(logs) < 2:
        return [100 * math.expm1(mean)] * 3
    half = controlled.T95.get(len(logs) - 1, 2.131) * statistics.stdev(logs) / math.sqrt(len(logs))
    return [100 * math.expm1(value) for value in (mean, mean - half, mean + half)]


def compare(rows, names):
    """Percent change with a 95% interval, one value per repetition."""
    first, second = names
    cells = {}
    for row in rows:
        cells.setdefault((row["workload"], row["mode"], row["clients"]), {}).setdefault(row["repetition"], {})[row["arm"]] = row
    result = []
    for cell, repetitions in cells.items():
        entry = {"cell": cell, "values": {}, "change": {}}
        for metric in METRICS:
            logs = {arm: [math.log(max(r[arm][metric], 1e-9)) for r in repetitions.values()] for arm in
                    (f"{first}-1", f"{first}-2", f"{second}-1", f"{second}-2")}
            pairs = list(zip(*(logs[f"{name}-{copy}"] for name in names for copy in (1, 2))))
            entry["change"][metric] = {"A/B": estimate([(a + b - c - d) / 2 for a, b, c, d in pairs]),
                                       f"A/A {first}": estimate([b - a for a, b, _, _ in pairs]),
                                       f"A/A {second}": estimate([d - c for _, _, c, d in pairs])}
            entry["values"][metric] = [math.exp(statistics.mean(logs[f"{n}-1"] + logs[f"{n}-2"])) for n in names]
        result.append(entry)
    return result


def summary(comparison, names, cpu):
    lines = [f"## {names[0]} against {names[1]}, {cpu}", ""]
    for metric in METRICS:
        lines += [f"### {metric}", "", f"| Cell | {names[0]} | {names[1]} | A/B % | A/A {names[0]} % | A/A {names[1]} % |",
                  "| --- | ---: | ---: | ---: | ---: | ---: |"]
        for entry in comparison:
            shown = ["%+.2f [%+.2f, %+.2f]" % tuple(change) for change in entry["change"][metric].values()]
            lines.append("| " + " ".join(map(str, entry["cell"])) + " | " + " | ".join(
                "%.4g" % value if value < 1000 else "%.0f" % value for value in entry["values"][metric]) + " | " + " | ".join(shown) + " |")
        lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--first", required=True, metavar="NAME=BINARY")
    parser.add_argument("--second", required=True, metavar="NAME=BINARY")
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=16)
    parser.add_argument("--clients", default=",".join(map(str, CLIENTS)))
    options = parser.parse_args()
    options.output.mkdir(parents=True, exist_ok=True)
    pairs = [value.split("=", 1) for value in (options.first, options.second)]
    names = [name for name, _ in pairs]
    arms = [f"{name}-{copy}" for name in names for copy in (1, 2)]
    clients = [int(value) for value in options.clients.split(",")]
    cells = [(w, m, c) for c in clients for w in run.WORKLOADS for m in MODES]
    cpu = next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines() if line.startswith("model name"))
    rows, begin = [], time.monotonic()
    with (options.output / "samples.jsonl").open("w") as stream:
        for repetition in range(1, options.repetitions + 1):
            # New files for every repetition, so that the place of one file cannot pass for a difference.
            for arm in arms:
                fresh = options.output / f"{arm}.new"
                shutil.copy(dict(pairs)[arm.rpartition("-")[0]], fresh)
                os.replace(fresh, options.output / arm)
            order = [arms[index] for index in controlled.SQUARE[(repetition - 1) % 4]]
            for workload, mode, count in cells:
                for arm in order:
                    try:
                        row = sample(options.output / arm, options.client, workload, mode, count, options.output / "server.log")
                    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as error:
                        # The first failure ends the run. A repeated sample would hide it.
                        print(f"::error::{arm} {workload} {mode} {count}, repetition {repetition}: {error}", flush=True)
                        print(json.dumps(dict(arm=arm, workload=workload, mode=mode, clients=count, repetition=repetition,
                                              error=str(error), tracked=run.connection_tracking())), file=stream, flush=True)
                        sys.exit(1)
                    row.update(arm=arm, workload=workload, mode=mode, clients=count, repetition=repetition, at=time.monotonic() - begin)
                    rows.append(row)
                    print(json.dumps(row), file=stream, flush=True)
    for arm in arms:
        (options.output / arm).unlink()
    comparison = compare(rows, names)
    (options.output / "comparison.json").write_text(json.dumps({"cpu": cpu, "names": names, "comparison": comparison}, indent=1))
    text = summary(comparison, names, cpu)
    (options.output / "summary.md").write_text(text)
    print(text)


if __name__ == "__main__":
    main()

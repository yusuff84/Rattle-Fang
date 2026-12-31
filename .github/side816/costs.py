#!/usr/bin/env python3
"""Count the scheduling work of one request and compare the completion listener before and after a change.

All limits are fixed here, before any result is known.
"""
import hashlib
import itertools
import json
import os
from pathlib import Path
import platform
import select
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "benchmarks"))
import run

HERE = Path(__file__).resolve().parent
CLIENTS = (16, 64, 256, 1024)
BATCH = 100
REQUESTS = 131072
COUNT_REPETITIONS = 2
PAIR_CELLS = ((1, 16), (1, 64), (2, 16), (2, 64))
PAIR_REPETITIONS = 9
PAIR_ARMS = ("base", "base-copy", "candidate")


def placements():
    cores = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        topology = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
        key = tuple(int((topology / name).read_text()) for name in ("physical_package_id", "core_id"))
        cores.setdefault(key, []).append(cpu)
    ordered = [cpu for _, threads in sorted(cores.items(), reverse=True) for cpu in threads]
    if len(ordered) != 4 or len(cores) != 2:
        raise SystemExit(f"unexpected topology: {cores}")
    # One server CPU leaves the other thread of its core idle. With three, one client thread shares a core.
    return {1: (ordered[:1], ordered[2:]), 2: (ordered[:2], ordered[2:]), 3: (ordered[:3], ordered[3:])}


class Tracer:
    def __init__(self, script, pid, log):
        self.log = log.open("w")
        self.process = subprocess.Popen(["sudo", "bpftrace", "-f", "json", str(HERE / script), str(pid)],
                                        stdout=subprocess.PIPE, stderr=self.log, text=True)
        while True:
            if not select.select([self.process.stdout], [], [], 60)[0]:
                raise RuntimeError("the tracer did not start")
            line = self.process.stdout.readline()
            if not line:
                raise RuntimeError(f"the tracer ended: {log.read_text()[-2000:]}")
            if '"ready\\n"' in line:
                break
        time.sleep(1)  # BEGIN can run before the last probe is attached.

    def stop(self):
        # sudo passes the signal on only if it comes from another process group or session.
        subprocess.run(["sudo", "pkill", "-INT", "-x", "bpftrace"], check=True)
        text, _ = self.process.communicate(timeout=60)
        self.log.close()
        maps = {}
        for line in text.splitlines():
            if line.strip():
                entry = json.loads(line)
                if entry.get("type") == "map":
                    maps.update(entry["data"])
                elif entry.get("type") == "lost_events":
                    raise RuntimeError(f"lost events: {entry}")
        return maps


def sample(binary, options, places, clients, output, name, tracer=None, requests=REQUESTS):
    logs = output / name
    logs.mkdir()
    server_cpus, client_cpus = places
    env = os.environ.copy()
    stdout = logs / "server.stdout.log"
    with stdout.open("w") as out, (logs / "server.stderr.log").open("w") as err:
        command, server_env = run.pinned([binary, *options], env, server_cpus)
        server = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=out, stderr=err, env=server_env)
        maps = None
        try:
            port = run.await_port(server, stdout)
            diagnostic = dict(trace=False, stagger_ms=0, spin=True, extended_tail=True)
            for phase, count, width in (("readiness", 1, 1), ("warmup", max(4, 4096 // clients), clients)):
                result, _ = run.request_phase(CLIENT, port, "plaintext", width, count, BATCH, logs, phase, env, cpus=client_cpus)
                if result["status"] != "passed":
                    raise RuntimeError(f"{phase} failed")
            observer = Tracer(tracer, server.pid, logs / "tracer.log") if tracer else None
            per_client = min(4096, requests // clients)
            result, _ = run.request_phase(CLIENT, port, "plaintext", clients, per_client, BATCH, logs, "measurement", env,
                                          server.pid, diagnostic, cpus=client_cpus)
            if observer:
                maps = observer.stop()
            rss = run.peak_rss(server.pid)
        finally:
            server.stdin.close()
            code = server.wait(timeout=30)
    if result["status"] != "passed" or code != 0:
        raise RuntimeError(f"{name}: {result['errors']} errors, exit {code}")
    window = result["server_cpu_window"]
    path = logs / "measurement.json"
    path.unlink()  # The percentiles stay. The raw times of every request would be gigabytes.
    return dict(name=name, clients=clients, requests=clients * per_client, connections=result["connections"],
                rps=result["requests_per_second"], latency_ms=result["latency_ms"],
                server_cpu_us=1e6 * window["delta_ticks"] / window["ticks_per_second"] / (clients * per_client),
                client_cpu_us=1e6 * result["client_cpu"]["seconds"] / (clients * per_client),
                peak_rss=rss, switches=result["server_context_switches"], errors=result["errors"], maps=maps)


def main():
    global CLIENT
    binaries, output = Path(sys.argv[1]), Path(sys.argv[2])
    CLIENT = binaries / "client"
    places = placements()
    report = dict(places=places, cpu=next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                                          if line.startswith("model name")),
                  kernel=platform.release(), clocksource=Path("/sys/devices/system/clocksource/clocksource0/current_clocksource").read_text().strip(),
                  binaries={path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(binaries.iterdir())},
                  counts=[], pairs=[], failures=[])

    def take(kind, **keys):
        try:
            report[kind].append(dict(keys.pop("tags"), **sample(**keys)))
        except (RuntimeError, subprocess.SubprocessError, ValueError, OSError) as error:
            report["failures"].append(dict(name=keys["name"], error=str(error)))
            subprocess.run(["sudo", "pkill", "-INT", "-x", "bpftrace"])
        (output / "costs.json").write_text(json.dumps(report, indent=1))

    # Ordinary listener of the base: counts, shares and an untraced control next to each other.
    for repetition in range(COUNT_REPETITIONS):
        for cpus, clients in itertools.product(places, CLIENTS):
            modes = (("plain", None), ("counts", "counts.bt"), ("shares", "shares.bt"))
            for mode, script in modes[repetition % 3:] + modes[:repetition % 3]:
                take("counts", tags=dict(arm="base", mode=mode, cpus=cpus, repetition=repetition), binary=binaries / "base", options=[],
                     places=places[cpus], clients=clients, output=output, name=f"{mode}-{cpus}-{clients}-{repetition}", tracer=script)
    # Counts of ordinary requests on a listener with completions, before and after the change.
    for arm in ("base", "candidate"):
        for cpus, clients in PAIR_CELLS:
            take("counts", tags=dict(arm=arm, mode="completion-counts", cpus=cpus, repetition=0), binary=binaries / arm,
                 options=["--completion"], places=places[cpus], clients=clients, output=output,
                 name=f"completion-{arm}-{cpus}-{clients}", tracer="counts.bt")
    orders = list(itertools.permutations(PAIR_ARMS))
    for repetition in range(PAIR_REPETITIONS):
        for cpus, clients in PAIR_CELLS:
            for arm in orders[repetition % len(orders)]:
                take("pairs", tags=dict(arm=arm, cpus=cpus, repetition=repetition), binary=binaries / arm, options=["--completion"],
                     places=places[cpus], clients=clients, output=output, name=f"pair-{arm}-{cpus}-{clients}-{repetition}")
    print(json.dumps(dict(counts=len(report["counts"]), pairs=len(report["pairs"]), failures=report["failures"])))
    if report["failures"]:
        raise SystemExit("some samples failed")


if __name__ == "__main__":
    main()

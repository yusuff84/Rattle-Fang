"""One server CPU and three client CPUs at a fixed rate: where do the rare delays of each build come from?

Arguments: directory with the binaries, rounds, further rounds with a tracer, number of this runner, servers.
The tracer records every change of the thread on the CPU of the server. A wait begins when a thread of the server that can still run loses this
CPU to another program, and ends when any thread of the server gets it back."""
import json, os, re, statistics, subprocess, sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

CELLS, BATCH, TOTAL, CALIBRATIONS = ((64, 50), (64, 80), (1024, 50)), 64, 131072, 3
TRACING = "/sys/kernel/tracing"
SWITCH = re.compile(r"\s(\d+\.\d+): sched_switch: .*?prev_pid=(\d+) prev_prio=\d+ prev_state=(\S+) ==> next_comm=(.*?) next_pid=(\d+) ")
LIMITS = (100, 200, 500, 1000)


def root(script):
    subprocess.run(["sudo", "sh", "-ec", f"cd {TRACING}; {script}"], check=True)


def server_pid(binaries):
    wanted = os.path.realpath(f"{binaries}/server")
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            if os.readlink(f"/proc/{pid}/exe") == wanted:
                return int(pid)
        except OSError:
            pass
    raise RuntimeError("found no server")


def counts(times, seconds):
    return {f"over_{limit}_us": round(sum(t >= limit for t in times) / seconds, 2) for limit in LIMITS} | {"max_us": round(max(times, default=0))}


def stalls(text, own):
    """What happened on the CPU of the server. Times in microseconds, counts for each second."""
    foreign, idle, waits, ends = defaultdict(list), [], [], []
    since = loser = last = begin = None
    for found in SWITCH.finditer(text):
        now, before, state, name, after = float(found[1]) * 1e6, int(found[2]), found[3], found[4], int(found[5])
        begin = begin or now
        if last and last[0] == 0:
            idle.append(now - last[1])
        elif last and last[0] not in own:
            foreign[re.split(r"[/:\-]?\d", last[2])[0]].append(now - last[1])
        if before in own and state.startswith("R") and after not in own and since is None:
            since, loser = now, before
        if after in own and since is not None:
            waits.append(now - since)
            # Whether another thread of the server gets the CPU, and whether the other program could go on.
            ends.append((now - since, after != loser, state.startswith("R")))
            since = None
        last = after, now, name
    if not last:
        raise RuntimeError("the tracer saw nothing")
    seconds = (last[1] - begin) / 1e6
    long = [end for end in ends if end[0] >= 100]
    most = sorted(foreign, key=lambda name: -sum(foreign[name]))[:5]
    return {"seconds": round(seconds, 3), "switches": round(len(SWITCH.findall(text)) / seconds), "waits": {"all": round(len(waits) / seconds, 2), **counts(waits, seconds)},
            "long_waits_that_another_thread_ends": round(sum(end[1] for end in long) / seconds, 2), "long_waits_that_preemption_ends": round(sum(end[2] for end in long) / seconds, 2),
            "idle": counts(idle, seconds), "foreign_ms_per_s": round(sum(map(sum, foreign.values())) / 1000 / seconds, 2),
            "foreign": {name: {"per_s": round(len(foreign[name]) / seconds, 2), "median_us": round(statistics.median(foreign[name])), "max_us": round(max(foreign[name]))} for name in most}}


def tracer(binaries, cpu):
    def start(_port):
        pid = server_pid(binaries)
        root(f"echo 0 > tracing_on; echo mono > trace_clock; echo {64 * 1024} > buffer_size_kb; echo {1 << cpu:x} > tracing_cpumask; "
             "echo > trace; echo 1 > events/sched/sched_switch/enable; echo 1 > tracing_on")

        def stop():
            root("echo 0 > tracing_on; echo 0 > events/sched/sched_switch/enable")
            own = {int(task) for task in os.listdir(f"/proc/{pid}/task")}
            text = subprocess.run(["sudo", "cat", f"{TRACING}/trace"], capture_output=True, text=True, errors="replace", check=True).stdout
            return {**stalls(text, own), "lost": len(re.findall(r"LOST", text))}
        return stop
    return start


def main():
    binaries, rounds, traced, runner, names = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), sys.argv[5:]
    place = g.layouts()["one"]
    rates = {}
    # Like the official matrix: closed-loop throughput, then the lower of the two medians.
    for clients in sorted({clients for clients, _ in CELLS}):
        closed = {name: [] for name in ("base", "axum")}
        for repetition in range(CALIBRATIONS):
            for name in g.balanced(list(closed), runner + repetition):
                closed[name].append(g.measure(f"{binaries}/client", f"{binaries}/{name}", place, clients, BATCH, 0, total=TOTAL)["rps"])
        rates[clients] = min(statistics.median(values) for values in closed.values())
        print(json.dumps({"capacity": rates[clients], "clients": clients, "closed": closed}), flush=True)
    for repetition in range(rounds + traced):
        mode = "plain" if repetition < rounds else "trace"
        wanted = names if mode == "plain" else [name for name in names if name != "axum"]
        for cell, (clients, share) in enumerate(CELLS):
            rate = round(rates[clients] * share / 100)
            for name in g.balanced(wanted, runner * (rounds + traced) + repetition + cell):
                watch = tracer(binaries, int(place[0])) if mode == "trace" else None
                row = g.measure(f"{binaries}/client", f"{binaries}/{name}", place, clients, BATCH, rate, total=TOTAL, watch=watch)
                print(json.dumps(dict(kind="tail", mode=mode, server=name, place="one-tail", clients=clients, batch=BATCH, share=share, rate=rate,
                                      repetition=repetition, **row)), flush=True)


if __name__ == "__main__":
    main()

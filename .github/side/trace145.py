"""What do the CPUs of a server run while another program shares them? Arguments: binaries, part (one or two), repetitions, number of this runner, folder for traces."""
import gzip, json, os, re, statistics, subprocess, sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

NAMES = {"one": ["due", "single", "pace", "late7"], "two": ["due", "pace", "late7", "axum"]}
# clients, requests per connection, share of the capacity
CELLS = {"one": [(64, 64, 0.85), (1024, 64, 0.85)], "two": [(64, 64, 0.7), (1024, 64, 0.7)]}
TRACING = Path("/sys/kernel/tracing")
YIELD = TRACING / "events/syscalls/sys_enter_sched_yield/enable"


def say(**row):
    print(json.dumps(row), flush=True)


def loops(cpus):
    """One program that never sleeps on each CPU of the server."""
    return [subprocess.Popen(["taskset", "-c", cpu, "sh", "-c", "while :; do :; done"]) for cpu in cpus.split(",")]


def neighbor(cpus, found=None):
    """Start the other program. With `found`, also record for a moment what the CPUs of the server run."""
    def start(_):
        processes = loops(cpus)

        def record():
            time.sleep(0.6)
            (TRACING / "trace").write_text("")
            (TRACING / "tracing_on").write_text("1")
            time.sleep(0.4)
            (TRACING / "tracing_on").write_text("0")
        recorder = threading.Thread(target=record) if found is not None else None
        if recorder:
            recorder.start()

        def end():
            if recorder:
                recorder.join()
            for process in processes:
                process.kill()
                process.wait()
            if recorder:
                found["neighbors"] = [process.pid for process in processes]
                found["lines"] = [line for line in (TRACING / "trace").read_text().splitlines() if "sched_" in line]
        return end
    return start


def compact(lines, cpus):
    """Switches of the CPUs of the server, wakeups of threads that they have to run and calls of sched_yield there. Times are microseconds."""
    events, cpus = [], {int(cpu) for cpu in cpus.split(",")}
    for line in lines:
        head = re.match(r"\s*(.+)-(\d+)\s+\[(\d+)\]\s+\S+\s+([\d.]+): (.*)", line)
        if not head:
            continue
        pid, cpu, at, rest = int(head[2]), int(head[3]), round(float(head[4]) * 1e6), head[5]
        if "sched_yield" in rest:
            if cpu in cpus:
                events.append((at, "Y", cpu, pid))
            continue
        fields = dict(part.split("=", 1) for part in rest.replace(" ==> ", " ").split() if "=" in part)
        if rest.startswith("sched_switch") and cpu in cpus:
            events.append((at, "S", cpu, int(fields["prev_pid"]), fields["prev_state"], int(fields["next_pid"]), fields["next_comm"]))
        elif rest.startswith("sched_wakeup") and int(fields["target_cpu"]) in cpus:
            events.append((at, "W", int(fields["target_cpu"]), int(fields["pid"]), fields["comm"]))
    return sorted(events, key=lambda event: event[0])


binaries, part, repetitions, runner = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
found = g.layouts()
client, place, names = f"{binaries}/client", {"one": found["one"], "two": found["split"]}[part], NAMES[part]
# This script stays away from the CPUs of the server.
os.sched_setaffinity(0, {int(cpu) for cpu in place[1].split(",")})
capacity = {}
for clients, batch in dict.fromkeys(cell[:2] for cell in CELLS[part]):
    rates = {name: statistics.median(g.measure(client, f"{binaries}/{name}", place, clients, batch, 0, total=65536, watch=neighbor(place[0]))["rps"] for _ in range(3))
             for name in ("base", "axum")}
    capacity[clients, batch] = min(rates.values())
    say(kind="capacity", place=f"trace-{part}", clients=clients, batch=batch, **rates)
(TRACING / "tracing_on").write_text("0")
(TRACING / "trace_clock").write_text("mono")
(TRACING / "buffer_size_kb").write_text("16384")
(TRACING / "events/sched/sched_wakeup/filter").write_text("||".join(f"target_cpu=={cpu}" for cpu in place[0].split(",")))
for event in ("sched_switch", "sched_wakeup"):
    (TRACING / f"events/sched/{event}/enable").write_text("1")
if YIELD.exists():
    YIELD.write_text("1")
else:
    print("no tracepoint for sched_yield", flush=True)
for repetition in range(repetitions):
    for cell, (clients, batch, share) in enumerate(CELLS[part]):
        rate = int(capacity[clients, batch] * share)
        for name in g.balanced(names, runner * repetitions + repetition + cell):
            trace = {}
            row = g.measure(client, f"{binaries}/{name}", place, clients, batch, rate, total=131072, watch=neighbor(place[0], trace))
            row.pop("trace", None)
            say(kind="fixed", server=name, place=f"trace-{part}", clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)
            events = compact(trace["lines"], place[0])
            with gzip.open(f"{sys.argv[5]}/trace.jsonl.gz", "at") as out:
                out.write(json.dumps({"server": name, "clients": clients, "rate": rate, "repetition": repetition, "cpus": place[0],
                                      **{key: row[key] for key in ("p50_ms", "p99_ms", "p99.9_ms", "rps", "server_cpus") if key in row},
                                      "neighbors": trace["neighbors"], "events": events}) + "\n")
            print("events", len(events), flush=True)

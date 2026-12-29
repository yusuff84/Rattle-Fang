"""Which threads does the CPU of a fully loaded server run, with and without another program on it? Arguments: binaries, part (busy or alone), repetitions, number of this runner, folder for traces."""
import json, statistics, subprocess, sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

NAMES = ["due", "due1", "dueturns", "single", "rest", "yields", "hand", "both"]
# clients, requests per connection
CELLS = [(64, 64), (1024, 64)]
TRACING = Path("/sys/kernel/tracing")


def say(**row):
    print(json.dumps(row), flush=True)


def loops(cpus):
    """One program that never sleeps on each CPU of the server."""
    return [subprocess.Popen(["taskset", "-c", cpu, "sh", "-c", "while :; do :; done"]) for cpu in cpus.split(",")]


def traced(cpus, found, is_busy):
    """Record for a moment which thread the CPU of the server runs."""
    def start(_):
        processes = loops(cpus) if is_busy else []

        def record():
            time.sleep(0.5)
            (TRACING / "trace").write_text("")
            (TRACING / "tracing_on").write_text("1")
            time.sleep(0.5)
            (TRACING / "tracing_on").write_text("0")
            found["neighbors"] = [process.pid for process in processes]
            found["lines"] = [line for line in (TRACING / "trace").read_text().splitlines() if "sched_" in line]
        recorder = threading.Thread(target=record)
        recorder.start()

        def end():
            recorder.join()
            for process in processes:
                process.kill()
                process.wait()
        return end
    return start


def compact(lines, cpu):
    """Switches of the CPU of the server and wakeups of threads that it has to run, with times in microseconds."""
    events = []
    for line in lines:
        head, _, rest = line.partition(": sched_")
        fields = dict(part.split("=", 1) for part in rest.replace(" ==> ", " ").split() if "=" in part)
        words = head.split()
        at = round(float(words[-1]) * 1e6)
        where = next(word for word in words if word.startswith("[") and word.endswith("]"))
        if rest.startswith("switch") and int(where[1:-1]) == int(cpu):
            events.append((at, "S", int(fields["prev_pid"]), fields["prev_state"], int(fields["next_pid"]), fields["next_comm"]))
        elif rest.startswith("wakeup") and int(fields["target_cpu"]) == int(cpu):
            events.append((at, "W", int(fields["pid"]), fields["comm"]))
    return sorted(events)


binaries, part, repetitions, runner = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
client, place = f"{binaries}/client", g.layouts()["one"]
(TRACING / "tracing_on").write_text("0")
(TRACING / "trace_clock").write_text("mono")
(TRACING / "buffer_size_kb").write_text("16384")
(TRACING / "events/sched/sched_wakeup/filter").write_text(f"target_cpu=={place[0]}")
for event in ("sched_switch", "sched_wakeup"):
    (TRACING / f"events/sched/{event}/enable").write_text("1")
for repetition in range(repetitions):
    for cell, (clients, batch) in enumerate(CELLS):
        for name in g.balanced(NAMES, runner * repetitions + repetition + cell):
            trace = {}
            row = g.measure(client, f"{binaries}/{name}", place, clients, batch, 0, total=196608, watch=traced(place[0], trace, part == "busy"))
            row.pop("trace", None)
            say(kind="free", server=name, place=f"trace-{part}", clients=clients, batch=batch, share=0, rate=0, repetition=repetition, **row)
            events = compact(trace["lines"], place[0])
            with open(f"{sys.argv[5]}/trace.jsonl", "a") as out:
                out.write(json.dumps({"server": name, "clients": clients, "repetition": repetition, **{key: row[key] for key in ("p50_ms", "p90_ms", "p99_ms", "p99.9_ms", "rps") if key in row},
                                      "neighbors": trace["neighbors"], "events": events}) + "\n")
            print("events", len(events), flush=True)

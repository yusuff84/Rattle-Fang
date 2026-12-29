"""Another program on the CPUs of the server never sleeps. What do the rules of the calls on demand change then, and
without it? Arguments: binaries, part (one, two, alone or trace), repetitions, number of this runner, folder for traces."""
import json, statistics, subprocess, sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

ARMS = {"one": ["base", "due", "single", "pace", "loyal", "brief", "alarm", "axum"],
        "two": ["base", "due", "pace", "brief", "alarm", "axum"],
        "alone": ["due", "single", "pace", "again", "loyal", "brief", "alarm", "axum"],
        "trace": ["single", "pace", "loyal", "brief", "alarm", "axum"]}
# clients, requests per connection, share of the capacity of the slower of master and Axum, or 0 for no limit
CELLS = {"one": [(64, 64, 0.4), (64, 64, 0.7), (64, 64, 0.85), (1024, 64, 0.7), (1024, 64, 0.85), (256, 1, 0.7), (64, 64, 0), (1024, 64, 0)],
         "two": [(64, 64, 0.4), (64, 64, 0.7), (1024, 64, 0.4), (1024, 64, 0.7), (256, 1, 0.7), (64, 64, 0)],
         "alone": [(64, 64, 0.65), (256, 64, 0.8), (1024, 64, 0.5), (1024, 64, 0.65), (1024, 64, 0.8), (256, 1, 0.6), (1024, 64, 0)],
         "trace": [(64, 64, 0.7), (1024, 64, 0.7)]}
TRACING = Path("/sys/kernel/tracing")


def say(**row):
    print(json.dumps(row), flush=True)


def loops(cpus):
    """One program that never sleeps on each CPU of the server."""
    return [subprocess.Popen(["taskset", "-c", cpu, "sh", "-c", "while :; do :; done"]) for cpu in cpus.split(",")]


def neighbor(cpus):
    def start(_):
        processes = loops(cpus)

        def end():
            for process in processes:
                process.kill()
                process.wait()
        return end
    return start


def traced(cpus, found):
    """The same, and record for a moment which thread the CPU of the server runs."""
    def start(_):
        processes = loops(cpus)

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
place_name = "split" if part == "two" else "one"
client, place, names, capacity = f"{binaries}/client", g.layouts()[place_name], ARMS[part], {}
watch = None if part == "alone" else neighbor(place[0])
if part == "trace":
    (TRACING / "tracing_on").write_text("0")
    (TRACING / "trace_clock").write_text("mono")
    (TRACING / "buffer_size_kb").write_text("16384")
    (TRACING / "events/sched/sched_wakeup/filter").write_text(f"target_cpu=={place[0]}")
    for event in ("sched_switch", "sched_wakeup"):
        (TRACING / f"events/sched/{event}/enable").write_text("1")
for clients, batch in dict.fromkeys(cell[:2] for cell in CELLS[part] if cell[2]):
    found = {name: statistics.median(g.measure(client, f"{binaries}/{name}", place, clients, batch, 0, total=65536, watch=watch)["rps"] for _ in range(3))
             for name in ("base", "axum")}
    capacity[clients, batch] = min(found.values())
    say(kind="capacity", place=f"near-{part}", clients=clients, batch=batch, **found)
for repetition in range(repetitions):
    for cell, (clients, batch, share) in enumerate(CELLS[part]):
        rate = int(capacity[clients, batch] * share) if share else 0
        for name in g.balanced(names, runner * repetitions + repetition + cell):
            trace = {}
            row = g.measure(client, f"{binaries}/{name}", place, clients, batch, rate, total=131072 if part in ("alone", "trace") else 65536,
                            watch=traced(place[0], trace) if part == "trace" else watch)
            row.pop("trace", None)
            say(kind="fixed" if share else "free", server=name, place=f"near-{part}", clients=clients, batch=batch, share=share, rate=rate, repetition=repetition, **row)
            if part == "trace":
                events = compact(trace["lines"], place[0])
                with open(f"{sys.argv[5]}/trace.jsonl", "a") as out:
                    out.write(json.dumps({"server": name, "clients": clients, "repetition": repetition, "p99_ms": row["p99_ms"], "p50_ms": row["p50_ms"],
                                          "neighbors": trace["neighbors"], "events": events}) + "\n")
                print("events", len(events), flush=True)

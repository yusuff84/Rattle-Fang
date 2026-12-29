"""Where does a slow request wait on a server with one CPU at 12,000 requests per second? Record what that CPU runs and when the segments of each
request arrive. In the second cell another client asks for a large response three times per second.
Arguments: echo servers, repetitions, number of this runner, folder for traces, servers. It has to run as root."""
import gzip, json, math, os, re, statistics, subprocess, sys, threading, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

TRACING = Path("/sys/kernel/tracing")
RATE, SECONDS, RECORDED = 12000, 8, 6.5
FIELD = re.compile(r"(\w+)[=:] ?([^\s,)]+)")
HEAD = re.compile(r"\s*(.+)-(\d+)\s+\[(\d+)\]\s+\S+\s+([\d.]+): (\w+)(.*)")


def put(name, value):
    (TRACING / name).write_text(value)


def prepare(cpu):
    put("tracing_on", "0")
    put("trace", "")
    put("trace_clock", "mono")
    put("buffer_size_kb", "131072")
    for event, wanted in (("sched/sched_switch", f"CPU=={cpu}"), ("sched/sched_wakeup", f"target_cpu=={cpu}"), ("sched/sched_wakeup_new", f"target_cpu=={cpu}"),
                          ("syscalls/sys_enter_sched_yield", f"CPU=={cpu}"), ("syscalls/sys_enter_epoll_wait", f"CPU=={cpu}"),
                          ("syscalls/sys_exit_epoll_wait", f"CPU=={cpu}"), ("syscalls/sys_enter_futex", f"CPU=={cpu}"), ("tcp/tcp_probe", "data_len>0")):
        put(f"events/{event}/filter", wanted)
        put(f"events/{event}/enable", "1")


def recorder(found):
    def start(port):
        def record():
            time.sleep(0.8)
            put("trace", "")
            put("tracing_on", "1")
            time.sleep(RECORDED)
            put("tracing_on", "0")
        thread = threading.Thread(target=record)
        thread.start()

        def end():
            thread.join()
            found["port"] = port
            with open(TRACING / "trace") as trace:
                found["events"] = compact(trace, port)
        return end
    return start


def port_of(address):
    return int(address.rsplit(":", 1)[1])


def compact(lines, port):
    """Switches (S), wakeups (W), yields (Y), waits and looks for reports (E, with the timeout), their answers (e), futex calls (F), requests (Q) that have
    reached the server and responses (R) that have reached the client, with the port of the client. Times are microseconds."""
    events, lost = [], 0
    for line in lines:
        if line.startswith("#"):
            continue
        if "LOST" in line:
            lost += 1
            continue
        head = HEAD.match(line)
        if not head:
            continue
        pid, at, name, rest = int(head[2]), round(float(head[4]) * 1e6, 1), head[5], head[6]
        fields = dict(FIELD.findall(rest))
        if name == "sched_switch":
            events.append((at, "S", int(fields["prev_pid"]), fields["prev_state"], int(fields["next_pid"]), fields["next_comm"]))
        elif name.startswith("sched_wakeup"):
            events.append((at, "W", int(fields["pid"]), pid))
        elif name == "sys_sched_yield":
            events.append((at, "Y", pid))
        elif name == "sys_epoll_wait":
            if "->" in rest:
                events.append((at, "e", pid, rest.rsplit("->", 1)[1].strip()))
            else:
                events.append((at, "E", pid, fields.get("timeout", rest)))
        elif name == "sys_futex":
            events.append((at, "F", pid, fields.get("op", rest)))
        elif name == "tcp_probe":
            local, remote = port_of(fields["src"]), port_of(fields["dest"])
            if port in (local, remote):
                events.append((at, "Q", remote) if local == port else (at, "R", local))
    events.sort(key=lambda event: event[0])
    if lost:
        print("lost events", lost, flush=True)
    # Every connection begins with a request. If most begin with a response, this kernel tells the addresses the other way round.
    first = {}
    for event in events:
        if event[1] in ("Q", "R"):
            first.setdefault(event[2], event[1])
    # Connections from before the recording count too, but at a moderate load they are idle most of the time.
    if list(first.values()).count("R") > len(first) / 2:
        print("addresses are the other way round", flush=True)
        events = [(event[0], {"Q": "R", "R": "Q"}.get(event[1], event[1]), *event[2:]) for event in events]
    return events


def residence(events):
    """Microseconds from the arrival of each request to that of its response."""
    waiting, times = {}, []
    for event in events:
        if event[1] == "Q":
            waiting.setdefault(event[2], event[0])
        elif event[1] == "R" and event[2] in waiting:
            begin = waiting.pop(event[2])
            times.append((event[0] - begin, begin, event[2]))
    return times


def large(program, cpus):
    """A client that asks for a large response three times per second."""
    def start(port):
        process = subprocess.Popen(["taskset", "-c", cpus, program, str(port), "large", "0", "3"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

        def end():
            process.communicate(timeout=30)
            assert process.returncode == 0, process.returncode
        return end
    return start


def both(*starts):
    def start(port):
        ends = [begin(port) for begin in starts]
        return lambda: [end() for end in ends]
    return start


def main():
    folder, repetitions, runner, out, names = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4], sys.argv[5].split(",")
    place = g.layouts()["one"]
    # This script stays away from the CPU of the server.
    os.sched_setaffinity(0, {int(cpu) for cpu in place[1].split(",")})
    client, clients = f"{folder}/client", 256
    total = RATE * SECONDS // clients * clients
    prepare(place[0])
    for repetition in range(repetitions):
        for cell, (name, options) in enumerate((("plain", ""), ("large", " --large"))):
            for server in g.balanced(names, runner * repetitions + repetition + cell):
                found = {}
                watch = recorder(found) if name == "plain" else both(recorder(found), large(f"{folder}/peer", place[1]))
                row = g.measure(client, f"{folder}/{server}{options}", place, clients, 64, RATE, total=total, watch=watch, keep=True)
                row.pop("trace", None)
                row.pop("sent", None)
                seen = [line.split()[1:] for line in row.pop("output", "").splitlines() if line.startswith("pace ")]
                if seen:
                    row["pace"] = [int(value) for value in seen[-1]]
                events = found["events"]
                times = sorted(time for time, *_ in residence(events))
                at = lambda share: times[math.ceil(len(times) * share) - 1] if times else None
                print(json.dumps({"kind": "fixed", "server": server, "place": f"trace-{name}", "clients": clients, "batch": 64, "share": RATE, "rate": RATE, "repetition": repetition,
                                  "events": len(events), "answered": len(times), "residence_us": [at(share) for share in (0.5, 0.9, 0.99, 0.999)], **row}), flush=True)
                with gzip.open(f"{out}/{name}-{server}-{repetition}.txt.gz", "wt") as file:
                    file.write(json.dumps({"server": server, "cell": name, "repetition": repetition, "rate": RATE, "p99_ms": row["p99_ms"], "p99.9_ms": row["p99.9_ms"]}) + "\n")
                    for event in events:
                        file.write(" ".join(map(str, event)) + "\n")


if __name__ == "__main__":
    main()

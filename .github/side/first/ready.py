"""Can a client see the short time in which Fang listens with the backlog of the standard library, before it asks for its own? (#799, from #117)

Clients on every CPU try to connect before the server has bound its port. The kernel gives port 0 the only port of the range, so they know it.
Each start is traced: both calls of listen, every handshake and every accept. The control connects the same way to a server that serves already."""
import json, os, random, shutil, signal, statistics, struct, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import first
from first import ACCEPTED, GRACE, LISTEN, LISTENING, QUEUED, STEP, us

PORT, PER_THREAD = 40000, 250
ARMS = {"fang-4096": ("fang", []), "fang-128": ("fang", ["--backlog=128"]), "gin": ("gin", [])}
COUNTERS = ("ListenOverflows", "ListenDrops", "TCPSynRetrans", "TCPReqQFullDrop", "TCPReqQFullDoCookies")


def counters():
    names, values = [line.split()[1:] for line in Path("/proc/net/netstat").read_text().splitlines() if line.startswith("TcpExt:")]
    found = dict(zip(names, map(int, values)))
    return {name: found[name] for name in COUNTERS}


def send_queue():
    line = subprocess.run(["ss", "-Hltn", f"sport = :{PORT}"], capture_output=True, text=True, check=True).stdout.split()
    return int(line[2])


def await_free_port():
    """A closed connection of the server before can hold the only port for a moment."""
    deadline = time.monotonic() + 10
    while subprocess.run(["ss", "-Hant", f"sport = :{PORT}"], capture_output=True, text=True, check=True).stdout.strip():
        if time.monotonic() > deadline: raise RuntimeError("the port stays in use")
        time.sleep(0.01)


def start(arm, early, binaries, output):
    name, options = ARMS[arm]
    steps = output / "steps.bin"
    await_free_port()
    # The server stops before its first instruction, so that the tracer knows its process.
    server = subprocess.Popen(["sh", "-c", 'kill -STOP $$; exec "$@"', "-", str(binaries / name), *options],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    os.waitid(os.P_PID, server.pid, os.WSTOPPED)
    tracer = subprocess.Popen(["sudo", str(binaries / "tracer"), str(binaries / "tracer.bpf.o"), str(PORT), str(server.pid), str(steps)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    if tracer.stdout.readline() != "ready\n": raise RuntimeError("the tracer did not start")
    before = counters()
    command = [str(binaries / "ready"), str(PORT), str(PER_THREAD)]
    if early:
        client = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
        time.sleep(0.02)  # All client threads run and get refusals. Their count shows it.
    server.send_signal(signal.SIGCONT)
    if server.stdout.readline() != f"READY {PORT}\n": raise RuntimeError("unexpected port")
    announced = time.monotonic_ns()
    if not early:
        time.sleep(0.05)
        client = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
    raw = json.loads(client.communicate(timeout=30)[0])
    after = counters()
    backlog = send_queue()
    tasks = os.listdir(f"/proc/{server.pid}/task")
    tracer.stdin.close()
    lost = json.loads(tracer.stdout.read())["lost"]
    tracer.wait()
    server.stdin.close()
    code = server.wait(timeout=10)
    events = sorted(STEP.iter_unpack(steps.read_bytes()))
    calls = [(at, a) for at, thread, a, _, _, _, kind in events if kind == LISTEN]
    ends = [at for at, _, _, _, _, _, kind in events if kind == LISTENING]
    queued = [at for at, _, _, _, _, _, kind in events if kind == QUEUED]
    accepted = [at for at, _, _, _, _, _, kind in events if kind == ACCEPTED]
    # Grace periods that a server thread waited for, as start after the first listen and length. The probe grows its own table beforehand.
    graces = [(us(at - a - ends[0]), us(a), thread == server.pid) for at, thread, a, _, _, _, kind in events if kind == GRACE and str(thread) in tasks]
    depth = highest = 0
    for _, change in sorted([(at, 1) for at in queued] + [(at, -1) for at in accepted]):
        depth += change
        highest = max(highest, depth)
    attempts = [attempt for thread in raw["threads"] for attempt in thread["attempts"]]
    wait = lambda part: dict(count=len(part), p50_us=us(statistics.median(part)), p99_us=us(first.percentile(sorted(part), 990)), max_us=us(max(part))) if part else dict(count=0)
    opened, window_end = ends[0], calls[1][0] if len(calls) > 1 else ends[0]
    groups = {"in-window": [], "before-first-accept": [], "later": []}
    for _, began, connected, answered, _ in attempts:
        name = "in-window" if connected and connected <= window_end else "before-first-accept" if connected and connected <= accepted[0] else "later"
        groups[name].append((answered or 0) - began)
    return dict(server=arm, early=early, exit=code, lost=lost, errors=[thread["error"] for thread in raw["threads"] if thread["error"]],
                refused=[thread["refused"] for thread in raw["threads"]], backlogs=[a for _, a in calls], final_backlog=backlog,
                graces=graces, window_us=us(window_end - opened), first_accept_us=us(accepted[0] - opened), announced_us=us(announced - opened),
                handshakes_in_window=sum(opened <= at <= window_end for at in queued), handshakes=len(queued), highest_queue=highest,
                pending=sum(attempt[4] for attempt in attempts), unanswered=sum(not attempt[3] for attempt in attempts),
                counters={name: after[name] - before[name] for name in COUNTERS}, wait={name: wait(part) for name, part in groups.items()})


def main():
    binaries, output, repetitions, runner = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve() / "ready", int(sys.argv[3]), int(sys.argv[4])
    output.mkdir(parents=True)
    subprocess.run(["sudo", "sysctl", "-q", "-w", f"net.ipv4.ip_local_port_range={PORT} {PORT}"], check=True)
    subprocess.run(["sudo", "sysctl", "-q", "-w", "net.ipv4.tcp_max_tw_buckets=0"], check=True)  # Nothing waits in TIME_WAIT.
    failed = 0
    for repetition in range(1, repetitions + 1):
        order = [(arm, early) for arm in ARMS for early in (True, False)]
        random.Random(f"ready-{runner}-{repetition}").shuffle(order)
        for arm, early in order:
            row = start(arm, early, binaries, output)
            failed += bool(row["exit"] or row["errors"] or row["lost"])
            print(json.dumps(dict(repetition=repetition, **row)), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

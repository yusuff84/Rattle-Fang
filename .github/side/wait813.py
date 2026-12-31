"""Split the CPU time of handlers that wait by kernel stage (#813, from #299 and #461).

Arguments: directory with the binaries, output directory, number of this runner.
Every arm runs plain (process CPU only), sampled (on-CPU stacks of the server CPUs) and counted (system calls).
The binaries are the same in all three modes, so plain against sampled and counted is the cost of the observer.

Rule for a candidate, fixed before its first run, on paired differences within one runner over plain samples:
- wait1: CPU per request at least 10% lower, and lower on at least 7 of 8 runners.
- wait20: CPU per request lower, and lower on at least 7 of 8 runners.
- The median A/A difference of `same` against `fang` stays within 2% in every cell, or the run is not used.
- none: CPU within the A/A range. P99, requests/s and peak RSS nowhere worse than the A/A range.

Run 53037297311 rejected candidate 1376916e (wait1 -9.24%, wait20 lower on 6 of 8). Setting the shared timer for a wait
that is already due raised its interrupt inside the call: 5.9 us per request at wait1. The next candidate asks epoll for one
more report instead. The rule stays the same, on new samples only.

Run 53042778313 rejected candidate cf2ddc4e: wait1 -44.17% on 8 of 8, but wait20 lower on 5 of 8 and about 15% higher on all
three Xeon 6975P-C. There the futex calls rose from 0.25 to 0.71 per request: a timer set for the next few microseconds wakes
a worker that needs the queue lock while the setter still holds it. The next candidate sets the timer for no less than 50 us.
Peak RSS at wait1 rose by about 0.5 MiB, so each sample now also records the worker threads that ran. Same rule, new samples."""
import collections, gzip, json, os, re, signal, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "benchmarks"))
import run

HZ = 1999
CALLS = ("timerfd_create", "timerfd_settime", "read", "close", "epoll_ctl", "epoll_wait", "epoll_pwait", "epoll_pwait2", "futex",
         "recvfrom", "sendto", "write", "writev", "accept4", "poll", "setsockopt", "fcntl", "shutdown")
CELLS = {
    "wait20": ("json", 1024, dict(wait_ms=20, batch=64, requests=32768, rate=8000)),
}
plain_phase, mode = run.request_phase, "plain"
FRAME = re.compile(r"^\s+[0-9a-f]+ (.+?)(?:\+0x[0-9a-f]+)?(?: \((.*)\))?$")


def fold(text, pid):
    """Keep the kernel frames and the innermost user frame, innermost first."""
    stacks = collections.Counter()
    for block in text.split("\n\n"):
        lines = block.strip("\n").split("\n")
        if len(lines) < 1 or not lines[0].strip():
            continue
        head = lines[0].split()
        owner = "server" if head[0] == str(pid) else "idle" if head[0] == "0" else "other"
        frames = []
        for line in lines[1:]:
            found = FRAME.match(line)
            if not found:
                continue
            name, image = found.groups()
            kernel = image is None or image.startswith("[") and image != "[unknown]" and image != "[vdso]"
            frames.append(name if kernel else "u:" + name)
            if not kernel:
                break
        stacks[owner, ";".join(frames)] += 1
    return [[owner, stack, count] for (owner, stack), count in stacks.most_common()]


def observed_phase(client, port, workload, clients, per_client, batch, logs, phase, *rest, **named):
    if phase != "measurement" or mode == "plain":
        result = plain_phase(client, port, workload, clients, per_client, batch, logs, phase, *rest, **named)
        if phase == "measurement":
            tasks = [(task / "status").read_text() for task in Path(f"/proc/{rest[1]}/task").iterdir()]
            waits = sorted(int(re.search(r"^voluntary_ctxt_switches:\s+(\d+)", text, re.M)[1]) for text in tasks)
            memory = {key: int(kib) for key, kib in re.findall(r"^(Rss\w+|VmHWM|VmStk):\s+(\d+)", tasks[0], re.M)}
            (logs / "threads.json").write_text(json.dumps(dict(memory_kib=memory, voluntary_switches=waits)))
        return result
    pid, cpus = rest[1], rest[2]["cpus"]["server"]
    data = logs / "perf.data"
    if mode == "sampled":
        command = ["perf", "record", "-q", "-e", "cpu-clock", "-F", str(HZ), "-g", "-a", "-C", ",".join(map(str, cpus)), "-o", str(data)]
    elif mode in ("fp", "dwarf"):
        command = ["perf", "record", "-q", "-e", "syscalls:sys_enter_futex", "-c", "1" if mode == "fp" else "20",
                   "--call-graph", mode, "-p", str(pid), "-o", str(data)]
    else:
        command = ["perf", "stat", "-x", ",", "-o", str(data), "-p", str(pid), "-e", ",".join(f"syscalls:sys_enter_{call}" for call in CALLS)]
    observer = subprocess.Popen(["sudo", "taskset", "-c", ",".join(map(str, rest[2]["cpus"]["client"])), *command],
                                stdout=subprocess.DEVNULL, stderr=(logs / "perf.err").open("w"))
    time.sleep(1)
    if observer.poll() is not None:
        raise RuntimeError("perf did not start: " + (logs / "perf.err").read_text()[-500:])
    try:
        result = plain_phase(client, port, workload, clients, per_client, batch, logs, phase, *rest, **named)
    finally:
        subprocess.run(["sudo", "pkill", "-INT", "-x", "perf"], check=False)
        observer.wait(timeout=60)
    if mode in ("fp", "dwarf"):
        text = subprocess.run(["sudo", "perf", "script", "-i", str(data), "-F", "trace,ip,sym"], check=True, capture_output=True, text=True).stdout
        sites = collections.Counter()
        for block in text.split("\n\n"):
            lines = [line.strip() for line in block.strip().split("\n")]
            operation = re.search(r"op: (0x[0-9a-f]+)", lines[0])
            frames = [" ".join(line.split()[1:]) for line in lines[1:]]
            sites[(operation[1] if operation else "?") + " " + ";".join(frames[:9])] += 1
        (logs / "calls.json").write_text(json.dumps(sites.most_common(60)))
        print("SITES", mode, sum(sites.values()), *(f"{count} {site}" for site, count in sites.most_common(12)), sep="\n  ", flush=True)
    elif mode == "sampled":
        text = subprocess.run(["sudo", "perf", "script", "-i", str(data), "-F", "pid,ip,sym,dso"], check=True, capture_output=True, text=True).stdout
        (logs / "sample.txt").write_text(text[:3000])
        (logs / "stacks.json").write_text(json.dumps(fold(text, pid)))
    else:
        counts = {}
        for line in subprocess.run(["sudo", "cat", str(data)], check=True, capture_output=True, text=True).stdout.splitlines():
            fields = line.split(",")
            if len(fields) > 2 and "sys_enter_" in fields[2]:
                counts[fields[2].split("sys_enter_")[1]] = int(fields[0]) if fields[0].isdigit() else None
        (logs / "calls.json").write_text(json.dumps(counts))
    subprocess.run(["sudo", "rm", "-f", str(data)], check=True)
    return result


def main():
    global mode
    bin_dir, output, runner = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), int(sys.argv[3])
    output.mkdir(parents=True)
    arms = sorted(path.name for path in bin_dir.iterdir() if path.name != "client")
    binaries = {path.name: path for path in bin_dir.iterdir()}
    places = run.placements(sorted(os.sched_getaffinity(0)))
    run.request_phase = observed_phase
    env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "LANG": "C"}
    turn = runner % len(arms)
    order = arms[turn:] + arms[:turn]
    # The second plain pass runs in the opposite order, so a slow drift of the machine cancels out.
    work = [(arm, kind) for kind in ("plain", "fp", "dwarf") for arm in order]
    with gzip.open(output / "samples.jsonl.gz", "wt") as out:
        for cell, (workload, clients, options) in CELLS.items():
            for number, (arm, mode) in enumerate(work):
                options = dict(CELLS[cell][2], variant=f"{cell}-{mode}-{number}", stagger_ms=0, trace=False, extended_tail=True, cpus=places["split"])
                if arm != "axum":
                    options.update(workers=64)
                    if options["wait_ms"]:
                        options.update(deferred=True)
                row = run.sample(arm, workload, clients, "keep-alive", runner + 1, binaries, output, env, options)
                logs = output / row["logs"]
                for name in ("stacks", "calls", "threads"):
                    if (logs / f"{name}.json").exists():
                        row[name] = json.loads((logs / f"{name}.json").read_text())
                row.update(cell=cell, observer=mode, runner=runner)
                out.write(json.dumps(row) + "\n")
                phase = row["measurement"] or {}
                print(cell, mode, arm, row["status"], row["reason"], phase.get("requests_per_second"),
                      run.server_cpu_us_per_request(phase) if phase.get("server_cpu_window") else None, flush=True)
                if (logs / "sample.txt").exists() and runner == 0 and cell == "wait1":
                    print((logs / "sample.txt").read_text()[:1500], row["stacks"][:3], flush=True)


main()

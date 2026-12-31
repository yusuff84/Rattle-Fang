"""Where does the CPU time of the server go when all versions serve the same number of requests per second? Every second repetition samples
the threads of the server with perf, the others count its system calls. Server and client on different cores, two CPUs each.
Arguments: those of repeat827.py."""
import collections, os, re, shutil, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repeat827 as repeat
import run

NAMES = ("release", "both", "crew", "axum")
CALLS = ("epoll_wait", "epoll_pwait", "epoll_ctl", "futex", "recvfrom", "read", "readv", "recvmsg", "sendto", "write", "writev", "sendmsg", "sched_yield", "accept4", "close", "shutdown", "setsockopt", "ioctl", "fcntl")
FRAME = re.compile(r"^\s+[0-9a-f]+ (.*) \((.*)\)$")
plain_take, probe = repeat.take, {}


def cells(part):
    return [repeat.Cell("reused", 64, 80, repeat.KEEP, False, None), repeat.Cell("reused", 64, 80, repeat.KEEP, True, None), repeat.Cell("reused", 64, 65, repeat.KEEP, True, None)]


def threads(pid):
    """Nanoseconds on a CPU, nanoseconds of waiting for one, and time slices, summed over the threads."""
    total = [0, 0, 0]
    for path in Path(f"/proc/{pid}/task").iterdir():
        try:
            for index, value in enumerate((path / "schedstat").read_text().split()):
                total[index] += int(value)
        except OSError:
            pass
    return total


def snapshot(pid):
    """The harness calls this right before and right after the measured client."""
    if not probe:
        return repeat.plain_snapshot(pid)
    if "process" not in probe:
        if probe["mode"] == "sample":
            command = ["perf", "record", "-q", "-e", "cpu-clock", "-F", "4000", "-g", "-p", str(pid), "-o", probe["path"]]
        else:
            events = ["context-switches", "cpu-migrations", "raw_syscalls:sys_enter", *(f"syscalls:sys_enter_{name}" for name in CALLS), "sched:sched_waking"]
            command = ["perf", "stat", "-x", ";", "-e", ",".join(events), "-p", str(pid), "-o", probe["path"]]
        probe["process"] = subprocess.Popen(["sudo", "-n", *command], stdout=subprocess.DEVNULL)
        time.sleep(1.0)
        probe["before"] = threads(pid)
        return repeat.plain_snapshot(pid)
    result = repeat.plain_snapshot(pid)
    probe["after"] = threads(pid)
    stop()
    return result


def stop():
    """Only perf that this script has started: sudo passes the signal on to it."""
    process = probe.get("process")
    if process and process.poll() is None:
        subprocess.run(["sudo", "-n", "kill", "-INT", str(process.pid)], check=False)
        process.wait(timeout=60)


def kind(frames):
    """The system call that a sample belongs to, or what else the thread did."""
    kernel = [name for name, place in frames if "kernel" in place or place.startswith("[") and place != "[vdso]"]
    for name in reversed(kernel):
        if name.startswith("__x64_sys_"):
            return name[10:]
    if any(name.startswith(("asm_sysvec", "asm_common_interrupt", "asm_exc")) for name in kernel):
        return "interrupt"
    if kernel:
        return "entry"
    return "clock" if frames and frames[0][1] == "[vdso]" else "user"


def profile(path):
    text = subprocess.run(["sudo", "-n", "perf", "script", "-i", path, "-F", "tid,time,ip,sym,dso"], capture_output=True, text=True, errors="replace").stdout
    count, kinds, own, within = 0, collections.Counter(), collections.Counter(), collections.Counter()
    for sample in text.split("\n\n"):
        frames = [match.groups() for match in map(FRAME.match, sample.splitlines()) if match]
        if not frames:
            continue
        found = kind(frames)
        count += 1
        kinds[found] += 1
        own[frames[0][0] if found not in ("user", "clock") else f"{found}: {frames[0][0]}"] += 1
        within.update({name for name, place in frames if "kernel" in place})
    return dict(samples=count, kinds=dict(kinds.most_common()), own=dict(own.most_common(90)), within=dict(within.most_common(170)))


def counts(path):
    found = {}
    for line in Path(path).read_text().splitlines():
        fields = line.split(";")
        if len(fields) > 2 and fields[0].isdigit():
            found[fields[2].replace("syscalls:sys_enter_", "")] = int(fields[0])
    return found


def take(arm, cell, repetition, diagnostic, binaries, output, env):
    probe.clear()
    if cell.group == "capacity":
        return plain_take(arm, cell, repetition, diagnostic, binaries, output, env)
    probe.update(mode="sample" if repetition % 2 else "count", path=str(output / "perf.data"))
    try:
        row = plain_take(arm, cell, repetition, diagnostic, binaries, output, env)
    finally:
        stop()
    try:
        row.update(requests=diagnostic["requests"], threads=[b - a for a, b in zip(probe["before"], probe["after"])])
        subprocess.run(["sudo", "-n", "chmod", "a+r", probe["path"]], check=True)
        shutil.copyfile(binaries[arm], output / "server")  # The names of its functions are read from the path where it ran.
        row.update(profile=profile(probe["path"])) if probe["mode"] == "sample" else row.update(calls=counts(probe["path"]))
    except Exception as error:
        row.update(status="failed", reason=f"no data of perf: {error!r}")
    subprocess.run(["sudo", "-n", "rm", "-f", probe["path"]], check=False)
    (output / "server").unlink(missing_ok=True)
    probe.clear()
    return row


repeat.SERVERS, repeat.cells, repeat.servers = {"two": NAMES}, cells, lambda part, cell: list(NAMES)
repeat.CALIBRATIONS, repeat.REPETITIONS = 3, {65: 8, 80: 8}
repeat.SIZES["reused"] = 2 * run.RATE_REQUESTS
repeat.take, repeat.cpu_snapshot = take, snapshot
if __name__ == "__main__":
    sys.exit(repeat.main())

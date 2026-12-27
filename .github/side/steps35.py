"""Two server CPUs at a medium fixed rate: what happens on them while the slowest requests wait?
Arguments: folder of the binaries, repetitions, runner."""
import bisect, json, math, os, re, socket, subprocess, sys, tempfile, threading, time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import gap_common as g

SERVERS = ("due", "t20", "solo", "stand", "axum")
CELLS = ((24000, False), (36000, False), (24000, True))


def tracer(cpus, spare):
    def start(port):
        name = tempfile.mktemp(prefix="trace-")
        sink, out = open(name, "w"), open(name)
        process = subprocess.Popen(["taskset", "-c", spare, "nice", "-n", "10", "sudo", "env", "BPFTRACE_PERF_RB_PAGES=8192", "bpftrace", str(HERE / "steps.bt"), str(port), *cpus],
                                   stdout=sink, stderr=subprocess.STDOUT)
        deadline = time.time() + 60
        while True:
            out.seek(0)
            if "READY" in out.read():
                break
            if process.poll() is not None or time.time() > deadline:
                out.seek(0)
                raise RuntimeError("bpftrace: " + out.read()[-2000:])
            time.sleep(0.05)
        time.sleep(0.5)

        def finish():
            subprocess.run(["sudo", "pkill", "-INT", "-x", "bpftrace"], check=True)
            process.wait(timeout=60)
            out.seek(0)
            os.unlink(name)
            return out.read()
        return finish
    return start


def quantiles(values, points=(0.5, 0.9, 0.99, 0.999, 0.9999)):
    ordered = sorted(values)
    return [round(ordered[math.ceil(len(ordered) * q) - 1], 1) for q in points] + [round(ordered[-1], 1)] if ordered else []


def analyze(text, name):
    """Times in microseconds."""
    requests, switches, calls = [], [], []
    for line in text.splitlines():
        try:
            kind, *rest = line.split(None, 5)
            if kind == "R":
                now, cpu, thread, total, held = map(int, rest[:4] + rest[4].split()[:1])
                requests.append((now / 1000, cpu, thread, total / 1000, held / 1000, line.endswith(" 1")))
            elif kind == "S": switches.append((int(rest[0]) / 1000, int(rest[1]), int(rest[2]), int(rest[3]), rest[4]))
            elif kind == "W": calls.append((int(rest[0]) / 1000, int(rest[1])))
        except (ValueError, IndexError):
            continue
    out = dict(requests=len(requests), switches=len(switches), calls=len(calls), lost=sum(map(int, re.findall(r"Lost (\d+) events", text))))
    if len(requests) < 1000: return dict(out, error=text[-1500:])
    requests.sort(); switches.sort(); calls.sort()
    threads = {pid for _, _, _, pid, comm in switches if comm == name}
    main = min(threads)
    # What ran on each CPU, and since when.
    lanes = {}
    for now, cpu, _, pid, comm in switches:
        what = "idle" if pid == 0 else "acceptor" if pid == main else "worker" if pid in threads else re.sub(r"[/:\-0-9].*", "", comm) or "?"
        lanes.setdefault(cpu, ([], []))
        lanes[cpu][0].append(now); lanes[cpu][1].append(what)
    ends = [r[0] for r in requests]
    out["total"], out["waited"], out["held"] = (quantiles([r[i] if i != 5 else r[3] - r[4] for r in requests]) for i in (3, 5, 4))
    out["later"] = quantiles([r[3] for r in requests if not r[5]])
    out["first"] = quantiles([r[3] for r in requests if r[5]])
    # From the call of a thread of the server until it runs.
    runs = {}
    for now, _, _, pid, _ in switches: runs.setdefault(pid, []).append(now)
    delays = []
    for now, pid in calls:
        if pid in threads and pid != main:
            at = bisect.bisect_right(runs[pid], now)
            if at < len(runs[pid]): delays.append(runs[pid][at] - now)
    out["called"] = quantiles(delays)
    # A slow handler is no waiting time.
    normal = [r for r in requests if r[4] < 900]
    slow = sorted(normal, key=lambda r: r[3])[-max(len(normal) // 1000, 1):]

    def state(start, end):
        """How long each combination of threads ran."""
        cuts = {start, end}
        for times, _ in lanes.values():
            cuts.update(times[bisect.bisect_right(times, start):bisect.bisect_left(times, end)])
        cuts, spent = sorted(cuts), Counter()
        for a, b in zip(cuts, cuts[1:]):
            now = []
            for times, whats in lanes.values():
                at = bisect.bisect_right(times, a) - 1
                now.append(whats[at] if at >= 0 else "?")
            workers = now.count("worker")
            rest = sorted(w for w in now if w != "worker")
            spent[f"{workers} worker" + ("s" if workers != 1 else "") + "".join(" + " + w for w in rest)] += b - a
        return spent

    spent, ahead, longest = Counter(), [], []
    for now, cpu, thread, total, held, _ in slow:
        spent.update(state(now - total, now))
        a, b = bisect.bisect_left(ends, now - total), bisect.bisect_left(ends, now)
        ahead.append(b - a)
        marks = [now - total, *ends[a:b], now]
        longest.append(max(y - x for x, y in zip(marks, marks[1:])))
    out["slow"] = dict(count=len(slow), total=round(sum(r[3] for r in slow) / len(slow), 1), held=round(sum(r[4] for r in slow) / len(slow), 1),
                       first=round(sum(r[5] for r in slow) / len(slow), 3), ahead=round(sum(ahead) / len(ahead), 1), longest_gap=round(sum(longest) / len(longest), 1),
                       spent={k: round(v / len(slow), 1) for k, v in spent.most_common(12)})
    # Slow requests come in groups. How many groups, and what the longest gaps without a response look like.
    slow_ends = sorted(r[0] for r in slow)
    out["slow"]["groups"] = 1 + sum(b - a > 1000 for a, b in zip(slow_ends, slow_ends[1:]))
    whole = state(requests[0][0], requests[-1][0])
    length = requests[-1][0] - requests[0][0]
    out["time"] = {k: round(v / length, 4) for k, v in whole.most_common(12)}
    return out


def slow_requests(pause):
    """Sends one request to the slow handler at a time, each on a new connection."""
    def start(port):
        stop, count = threading.Event(), [0]

        def ask():
            while not stop.wait(pause):
                with socket.create_connection(("127.0.0.1", port), timeout=10) as wire:
                    wire.sendall(b"GET /json HTTP/1.0\r\n\r\n")
                    answer = b""
                    while part := wire.recv(4096):
                        answer += part
                assert answer.startswith(b"HTTP/1.0 200 "), answer[:80]
                count[0] += 1

        thread = threading.Thread(target=ask)
        thread.start()

        def end():
            stop.set()
            thread.join()
            return count[0]
        return end
    return start


def run(binaries, command, place, rate, watch, is_mixed):
    def both(port):
        finish = watch(port)
        rest = slow_requests(0.3)(port) if is_mixed else None

        def end():
            if rest: rest()
            return finish()
        return end
    row = g.measure(str(binaries / "client"), command, place, 256, 64, rate, total=rate * 5 // 256 * 256, watch=both, keep=True)
    row.pop("sent")
    for line in row.pop("output").splitlines():
        if line.startswith("pace "):
            row["pace"] = [int(x) for x in line.split()[1:]]
    return row


def main():
    binaries, repetitions, runner = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    place = g.layouts()["split"]
    print("servers", [server for server in SERVERS if (binaries / server).exists()], flush=True)
    for repetition in range(repetitions):
        for number, (rate, is_mixed) in enumerate(CELLS):
            names = [n for n in SERVERS if not (is_mixed and n == "axum")]
            for server in g.balanced(names, (runner - 1) * repetitions + repetition + number):
                watch = tracer(place[0].split(","), place[1].split(",")[-1])
                command = f"{binaries}/{server}" + (" --wait-ms=1 --mixed" if is_mixed else "")
                sample = run(binaries, command, place, rate, watch, is_mixed)
                sample["trace"] = analyze(sample["trace"], server)
                print(json.dumps(dict(kind="fixed", place="split-rare1" if is_mixed else "split", mode="traced", server=server, clients=256, batch=64, share=rate, rate=rate,
                                      repetition=repetition, **sample)), flush=True)


if __name__ == "__main__":
    main()

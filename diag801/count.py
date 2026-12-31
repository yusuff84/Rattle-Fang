#!/usr/bin/env python3
"""Count allocations and stored bytes of single exchanges in an unchanged server executable.

Lackey reports every instruction and memory access. The driver sends one exchange at a time and keeps the part of the
log that belongs to it. A shadow call stack from the calls and returns attributes each access and each allocation.
A second run under GDB records the arguments of the same functions, because Lackey shows no registers.
"""
import argparse, bisect, collections, json, os, re, socket, subprocess, sys, time
from pathlib import Path

HOST = b"Host: 127.0.0.1:41234\r\n"
FIELDS = [(b"User-Agent", b"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"), (b"Accept", b"text/html,application/json;q=0.9"),
          (b"Accept-Language", b"en-US,en;q=0.5"), (b"Accept-Encoding", b"gzip, deflate, br"), (b"Cache-Control", b"no-cache"),
          (b"Cookie", b"session=0123456789abcdef; theme=dark"), (b"X-Request-Id", b"0123456789abcdef0123456789abcdef")]


def get(path=b"/plaintext", fields=1):
    more = [FIELDS[i % len(FIELDS)] for i in range(fields - 1)]
    return b"GET " + path + b" HTTP/1.1\r\n" + HOST + b"".join(n + (b"-%d" % i) + b": " + v + b"\r\n" for i, (n, v) in enumerate(more)) + b"\r\n"


def post(size):
    return b"POST /plaintext HTTP/1.1\r\n" + HOST + b"Content-Length: %d\r\n\r\n" % size + b"x" * size


def chunked(size, chunk):
    body = b"".join(b"%x\r\n" % min(chunk, size - at) + b"x" * min(chunk, size - at) + b"\r\n" for at in range(0, size, chunk))
    return b"POST /plaintext HTTP/1.1\r\n" + HOST + b"Transfer-Encoding: chunked\r\n\r\n" + body + b"0\r\n\r\n"


# Name, whether the connection is reused, the pieces to send, and how many responses follow.
SCENARIOS = [
    ("plaintext fresh", False, [get()], 1), ("plaintext reused", True, [get()], 1), ("json reused", True, [get(b"/json")], 1),
    ("12 fields reused", True, [get(fields=12)], 1), ("32 fields reused", True, [get(fields=32)], 1),
    ("plaintext in 2 pieces", True, [get()[:30], get()[30:]], 1),
    ("plaintext in 1-byte pieces", True, [bytes([b]) for b in get()], 1),
    ("2 pipelined", True, [get() * 2], 2),
    ("body 13 B", True, [post(13)], 1), ("body 1 KiB", True, [post(1024)], 1), ("body 16 KiB", True, [post(16384)], 1),
    ("body 64 KiB", True, [post(65536)], 1), ("chunked 16 KiB by 4 KiB", True, [chunked(16384, 4096)], 1),
]
REPEAT = 3
WATCHED = re.compile(r"^(heap::alloc::impl-Allocator-for-Heap::(allocate|allocate_zeroed|reallocate|deallocate)|heap::alloc::impl-Heaps::(relocate|map|allocate_slowly)"
                     r"|global::extern-(allocate|allocate_zeroed|reallocate|deallocate)|alloc::vec::buffer::resize)(#[0-9a-f]+)?$")


def answer(connection, count):
    data, sizes = b"", []
    while len(sizes) < count:
        while True:
            head, mark, rest = data.partition(b"\r\n\r\n")
            length = re.search(rb"(?i)content-length: *(\d+)", head) if mark else None
            if length and len(rest) >= int(length[1]):
                sizes.append(len(head) + 4 + int(length[1]))
                data = rest[int(length[1]):]
                break
            part = connection.recv(65536)
            if not part:
                raise RuntimeError(f"closed after {data[:200]!r}")
            data += part
    return sizes


def drive(port, note):
    """`note` returns a position in the log that is being written."""
    result = []
    for name, reused, pieces, responses in SCENARIOS:
        for repetition in range(REPEAT):
            with socket.create_connection(("127.0.0.1", port), timeout=120) as connection:
                connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                if reused:
                    for _ in range(2):
                        connection.sendall(get())
                        answer(connection, 1)
                    time.sleep(0.4)
                start = note()
                for index, piece in enumerate(pieces):
                    if index:
                        time.sleep(0.05)
                    connection.sendall(piece)
                try:
                    sizes = answer(connection, responses)
                except (RuntimeError, OSError) as error:
                    print(name, error, file=sys.stderr)
                    sizes = []
                time.sleep(0.4)
                result.append(dict(name=name, repetition=repetition, start=start, end=note(), request=sum(map(len, pieces)), response=sizes))
            time.sleep(0.2)
    return result


def code(binary):
    text = subprocess.check_output(["objdump", "-d", "--no-show-raw-insn", str(binary)], text=True, errors="replace")
    starts, names, kind, after = [], [], {}, {}
    previous = None
    for line in text.splitlines():
        header = re.match(r"([0-9a-f]+) <(.+)>:$", line)
        if header:
            starts.append(int(header[1], 16))
            names.append(re.sub(r"#[0-9a-f]+$", "", header[2]))
            continue
        row = re.match(r"\s*([0-9a-f]+):\s+(\S+)", line)
        if not row:
            continue
        address = int(row[1], 16)
        if previous is not None:
            after[previous] = address
            previous = None
        op = row[2]
        if op.startswith("call"):
            kind[address], previous = "call", address
        elif op.startswith("ret") or "ret" == op[-3:]:
            kind[address] = "ret"
        elif op == "syscall":
            kind[address], previous = "syscall", address
    return starts, names, kind, after


def lackey(binary, loader, output):
    log = output / "lackey.log"
    server = subprocess.Popen(["valgrind", "--tool=lackey", "--basic-counts=no", "--trace-mem=yes", f"--log-file={log}",
                               str(loader), str(binary), "server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        port = int(server.stdout.readline().split()[1])
        time.sleep(3)
        windows = drive(port, lambda: log.stat().st_size)
        maps = Path(f"/proc/{server.pid}/maps").read_text()
    finally:
        server.kill()
        server.wait()
    regions = []
    for line in maps.splitlines():
        span, mode, offset, _, _, *path = line.split(maxsplit=5)
        low, high = (int(v, 16) for v in span.split("-"))
        regions.append((low, high, mode, int(offset, 16), path[0].strip() if path else ""))
    mine = [r for r in regions if os.path.basename(r[4]) == binary.name]
    base = min(r[0] for r in mine)
    starts, names, kind, after = code(binary)
    lows = [r[0] for r in regions]
    size = starts[-1] + 65536

    library = re.compile(r"^(heap|alloc|core|std|_|global)")
    root = re.compile(r"::(serve|read_and_advance)$")

    def owner(stack, name):
        """The innermost function outside the libraries, or None if the thread is not serving a request."""
        chain = [name] + [frame[0] for frame in reversed(stack)]
        if not any(root.search(one) for one in chain):
            return None
        return next((one for one in chain if not library.match(one)), name)

    def function(address):
        return names[bisect.bisect_right(starts, address) - 1]

    results = []
    with log.open("rb") as stream:
        for window in windows:
            stream.seek(window["start"])
            text = stream.read(window["end"] - window["start"]).decode(errors="replace")
            stack, parked, expected, sp = [], {}, None, 0
            instructions, stores, loads = collections.Counter(), collections.Counter(), collections.Counter()
            calls, entered = collections.Counter(), []
            current, at, last = "?", 0, None
            stage, known = None, None
            work = collections.Counter()
            for line in text.splitlines():
                if len(line) < 4 or line[:2] == "==":
                    continue
                what = line[:3].strip()
                try:
                    address, length = line[3:].split(",")
                    address, length = int(address, 16), int(length)
                except ValueError:
                    continue
                if what == "I":
                    at = address - base
                    if not 0 <= at < size:
                        current, last = "outside", None
                        continue
                    if last == "syscall" and at != expected:
                        parked.setdefault(expected, []).append(stack)
                        waiting = parked.get(at)
                        stack = waiting.pop() if waiting else []
                    elif last == "ret" and stack and at != stack[-1][1]:
                        while stack and at != stack[-1][1]:
                            stack.pop()
                        if stack:
                            stack.pop()
                    elif last == "ret" and stack:
                        stack.pop()
                    if last == "call":
                        name = function(at)
                        stack.append((current, expected))
                        calls[name] += 1
                        if WATCHED.match(name):
                            entered.append([name] + [frame[0] for frame in reversed(stack[-9:])])
                    current = function(at)
                    instructions[current] += 1
                    if known != (current, len(stack), id(stack), last):
                        stage = owner(stack, current)
                        known = (current, len(stack), id(stack), last)
                    if stage:
                        work[stage] += 1
                    last = kind.get(at)
                    if last in ("call", "syscall"):
                        expected = after.get(at)
                elif current != "outside":
                    if last == "call" and what == "S":
                        sp = address
                        continue
                    index = bisect.bisect_right(lows, address) - 1
                    region = regions[index] if index >= 0 else None
                    own = bisect.bisect_right(lows, sp) - 1
                    place = "stack" if index == own else "image" if region and os.path.basename(region[4]) == binary.name else "heap"
                    if what in ("S", "M"):
                        stores[(stage, current, place)] += length
                    if what in ("L", "M"):
                        loads[(stage, current, place)] += length
            row = dict(window, instructions=dict(instructions), work=dict(work), calls=dict(calls), entered=entered,
                       stores=[[*key, value] for key, value in stores.items()], loads=[[*key, value] for key, value in loads.items()])
            row["log_bytes"] = row.pop("end") - row.pop("start")
            results.append(row)
    log.unlink()
    return results


GDB = r'''
import gdb, re
log = open(LOG, "w", buffering=1)
class Entry(gdb.Breakpoint):
    def __init__(self, name):
        super().__init__("*%d" % NAMES[name], internal=True)
        self.silent, self.label = True, name
    def stop(self):
        values = [int(gdb.parse_and_eval("(unsigned long)$" + r)) for r in ("rdi", "rsi", "rdx", "rcx", "r8", "r9")]
        log.write(self.label + " " + " ".join(map(str, values)) + "\n")
        return False
gdb.execute("set pagination off"); gdb.execute("set confirm off"); gdb.execute("set print thread-events off")
gdb.execute("starti < %s > %s" % (FIFO, READY), to_string=True)
low = min(int(row.split()[0], 16) for row in gdb.execute("info proc mappings", to_string=True).splitlines() if BINARY in row)
NAMES = {name: low + address for name, address in ADDRESSES.items()}
for name in NAMES: Entry(name)
gdb.execute("continue", to_string=True)
'''


def arguments(binary, output):
    """The argument registers at each entry of the allocator, in order, for the same exchanges."""
    starts, names, _, _ = code(binary)
    raw = subprocess.check_output(["nm", str(binary)], text=True, errors="replace")
    addresses = {}
    for start, name in zip(starts, names):
        if WATCHED.match(name):
            addresses[f"{name}@{start:x}".replace(" ", "")] = start
    fifo, ready, log = output / "stdin", output / "ready", output / "entries"
    for path in (fifo, ready, log):
        path.unlink(missing_ok=True)
    os.mkfifo(fifo)
    script = output / "entries.gdb.py"
    script.write_text(f"LOG={str(log)!r}; FIFO={str(fifo)!r}; READY={str(ready)!r}; BINARY={binary.name!r}; ADDRESSES={addresses!r}\n" + GDB)
    with (output / "gdb.log").open("w") as out:
        debugger = subprocess.Popen(["gdb", "-q", "-nx", "-batch", "-x", str(script), str(binary)], stdin=subprocess.DEVNULL, stdout=out, stderr=out)
    hold = os.open(fifo, os.O_RDWR)
    try:
        deadline = time.monotonic() + 60
        while not (ready.exists() and b"READY" in ready.read_bytes()):
            if debugger.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("no server under GDB: " + (output / "gdb.log").read_text()[-2000:])
            time.sleep(0.1)
        time.sleep(1)
        windows = drive(int(ready.read_text().split()[1]), lambda: log.stat().st_size)
    finally:
        subprocess.run(["pkill", "-KILL", "-P", str(debugger.pid)])
        debugger.kill()
        debugger.wait()
        os.close(hold)
    text = log.read_bytes()
    for window in windows:
        window["entries"] = [line.split() for line in text[window.pop("start"):window.pop("end")].decode().splitlines()]
    return windows


def scenario_calls(binary, output):
    """System calls of each scenario, without those of idle threads that wait for a connection."""
    log = output / "scenarios.strace"
    server = subprocess.Popen(["strace", "-f", "-s", "0", "-o", str(log), str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        port = int(server.stdout.readline().split()[1])
        time.sleep(1)
        windows = drive(port, lambda: log.stat().st_size)
    finally:
        server.stdin.close()
        server.wait(timeout=30)
    text = log.read_bytes()
    for window in windows:
        part = text[window.pop("start"):window.pop("end")].decode(errors="replace")
        window["calls"] = collections.Counter(re.findall(r"(?m)^\d+ +(\w+)\(", part))
        window["received"] = [int(n) for n in re.findall(r"(?m)(?:recvfrom|read)\b.*= (\d+)$", part)]
    log.unlink()
    return windows


def syscalls(binary, output):
    """System calls of one kept connection that sends 50 requests, each after the response before it."""
    log = output / "strace.log"
    server = subprocess.Popen(["strace", "-f", "-o", str(log), str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    port = int(server.stdout.readline().split()[1])
    time.sleep(1)
    counts = {}
    with socket.create_connection(("127.0.0.1", port)) as connection:
        for request in range(60):
            if request == 10:
                time.sleep(0.05)
                before = log.stat().st_size
            connection.sendall(get())
            answer(connection, 1)
            time.sleep(0.002)
        after = log.stat().st_size
        text = log.read_bytes()[before:after].decode(errors="replace")
    server.stdin.close()
    server.wait(timeout=30)
    for line in text.splitlines():
        call = re.match(r"\d+ +(\w+)\(", line)
        if call:
            counts[call[1]] = counts.get(call[1], 0) + 1
    return {"requests": 50, "calls": counts, "sample": text.splitlines()[-60:]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("name")
    parser.add_argument("binary", type=Path)
    parser.add_argument("loader", type=Path)
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    work = options.output / options.name
    work.mkdir(parents=True, exist_ok=True)
    result = {}
    for part, action in (("syscalls", lambda: syscalls(options.binary, work)), ("scenarios", lambda: scenario_calls(options.binary, work)),
                         ("arguments", lambda: arguments(options.binary, work)),
                         ("trace", lambda: lackey(options.binary, options.loader, work))):
        begin = time.monotonic()
        try:
            result[part] = action()
        except Exception as error:  # Keep the other parts of a diagnostic run.
            result[part] = None
            print(f"::error::{options.name} {part}: {error!r}")
        print(options.name, part, round(time.monotonic() - begin, 1), "s", flush=True)
        (options.output / f"{options.name}.json").write_text(json.dumps(result))


if __name__ == "__main__":
    main()

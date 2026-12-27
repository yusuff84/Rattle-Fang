"""How many system calls does one request need, and does a server read the clock with system calls? Arguments: folder of the binaries, servers separated by commas."""
import ctypes, json, os, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).parent
BINARIES, SERVERS = Path(sys.argv[1]), sys.argv[2].split(",")
NAMES = {0: "read", 1: "write", 3: "close", 7: "poll", 20: "writev", 24: "sched_yield", 35: "nanosleep", 44: "sendto", 45: "recvfrom", 48: "shutdown", 54: "setsockopt",
         55: "getsockopt", 202: "futex", 228: "clock_gettime", 230: "clock_nanosleep", 232: "epoll_wait", 233: "epoll_ctl", 281: "epoll_pwait", 288: "accept4", 441: "epoll_pwait2"}


def vdso():
    for line in open("/proc/self/maps"):
        if "[vdso]" in line:
            start, end = (int(x, 16) for x in line.split()[0].split("-"))
            Path("vdso.so").write_bytes(ctypes.string_at(start, end - start))
    subprocess.run(["readelf", "-lW", "--dyn-syms", "-d", "vdso.so"], check=True)


def main():
    vdso()
    subprocess.run([str(BINARIES / "clocks")], check=True)
    for connections, batch, requests in ((64, 64, 200000), (64, 1, 40000)):
        for name in SERVERS:
            with tempfile.TemporaryFile("w+") as out:
                server = subprocess.Popen(["taskset", "-c", "0", str(BINARIES / name)], stdin=subprocess.PIPE, stdout=out)
                try:
                    while True:
                        out.seek(0)
                        line = out.read()
                        if line.endswith("\n"): break
                        if server.poll() is not None: raise RuntimeError(server.returncode)
                        time.sleep(0.02)
                    port = line.split()[1]
                    storm = ["taskset", "-c", "1-3", str(BINARIES / "storm"), port, str(connections), str(batch), str(requests), "2", "0", "1"]
                    plain = json.loads(subprocess.run(storm, check=True, capture_output=True, text=True).stdout)
                    trace = subprocess.Popen(["sudo", "bpftrace", "-e", f"BEGIN {{ printf(\"READY\\n\"); }} tracepoint:raw_syscalls:sys_enter /pid == {server.pid}/ {{ @[args.id] = count(); }}"],
                                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                    while "READY" not in trace.stdout.readline(): pass
                    traced = json.loads(subprocess.run(storm, check=True, capture_output=True, text=True).stdout)
                    subprocess.run(["sudo", "pkill", "-INT", "-x", "bpftrace"], check=True)
                    calls = {}
                    for text in trace.communicate(timeout=60)[0].splitlines():
                        if text.startswith("@["):
                            number, count = text[2:].split("]:")
                            calls[NAMES.get(int(number), number)] = round(int(count) / requests, 3)
                    print(json.dumps({"server": name, "cell": f"{connections}x{batch}", "rps": round(requests / plain["seconds"]), "calls": dict(sorted(calls.items(), key=lambda x: -x[1]))}), flush=True)
                finally:
                    server.stdin.close()
                    server.wait(timeout=60)


main()

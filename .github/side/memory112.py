"""Where the resident memory of servers is after the same load: python3 memory112.py <folder with the builds> <client> <rounds> <build>..."""
import json, os, statistics, subprocess, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from gap_common import balanced, fresh, load

folder, client, rounds, names = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), sys.argv[4:]


def parts(pid, server):
    """Resident KiB of each kind of mapping."""
    found, kind = {}, None
    for line in Path(f"/proc/{pid}/smaps").read_text().splitlines():
        head = line.split()
        if "-" in head[0] and not head[0].endswith(":"):
            path = line.split(None, 5)[5].strip() if len(head) > 5 else ""
            rights = head[1]
            if path.startswith(server):
                kind = "code" if "x" in rights else "data" if "w" in rights else "constants"
            elif path.startswith("["): kind = path
            else: kind = "memory" if not path else "libraries"
        elif head[0] == "Rss:":
            found[kind] = found.get(kind, 0) + int(head[1])
    found["all"] = sum(found.values())
    return found


def sample(name, clients):
    with tempfile.TemporaryFile("w+") as out:
        command = fresh(str(folder / name))
        server = subprocess.Popen(["taskset", "-c", "0-3", *command], stdin=subprocess.PIPE, stdout=out)
        try:
            while True:
                out.seek(0)
                line = out.read()
                if line.endswith("\n"): break
                if server.poll() is not None: raise RuntimeError(f"server ended with {server.returncode}")
                time.sleep(0.02)
            port = int(line.split()[1])
            before = parts(server.pid, command[0])
            seconds, count, row = load(client, port, "0-3", clients, 16, 65536)
            assert not row["errors"] and count == 65536
            return before, parts(server.pid, command[0])
        finally:
            server.stdin.close()
            server.wait(timeout=60)


for name in names:
    print(name, subprocess.run(["size", "-B", str(folder / name)], capture_output=True, text=True).stdout.splitlines()[1].split()[:3], os.path.getsize(folder / name), flush=True)
rows = {}
for clients in (16, 256):
    for turn in range(rounds):
        for name in balanced(names, turn):
            for when, found in zip(("start", "load"), sample(name, clients)):
                for kind, size in found.items(): rows.setdefault((clients, when, kind), {}).setdefault(name, []).append(size)
            print(json.dumps({"kind": "memory", "clients": clients, "round": turn, "name": name, "rss": rows[clients, "load", "all"][name][-1]}), flush=True)
for (clients, when, kind), found in sorted(rows.items(), key=str):
    line = " ".join(f"{name} {statistics.median(found.get(name, [0])):8.0f} ({min(found.get(name, [0]))}..{max(found.get(name, [0]))})" for name in names)
    print(f"MEMORY {clients:4} {when:5} {kind:10} {line}", flush=True)

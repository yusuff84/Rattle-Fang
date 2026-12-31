"""Callgrind instructions and allocator calls of one keep-alive request, for each response shape and two servers."""
import concurrent.futures, importlib.util, json, re, socket, subprocess, sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("hot_path", Path(__file__).parents[2] / "tools/hot-path/hot_path.py")
hot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hot)
SHAPES = {"plaintext": b"Hello, World!", "json": b'{"message":"Hello, World!"}', "body1k": b"x" * 1024, "body16k": b"x" * 16384,
          "body64k": b"x" * 65536, "dense": b"x" * 13}
hot.WORKLOADS = SHAPES
LOW, HIGH = 300, 1300
ALLOCATOR = re.compile(r"alloc|relocate|resize|::grow|set_capacity|reserve|add_slots|give_back|memcpy|copy_from", re.I)


def one(job):
    server, name, repetition = job
    profiles = []
    for requests in (LOW, HIGH):
        out = Path(sys.argv[4]) / f"{Path(server).name[:8]}-{name}-{requests}-{repetition}.callgrind"
        hot.emulate(server, sys.argv[3], name, requests, out)
        profiles.append(hot.parse_counts(out.read_text(errors="replace")))
        out.unlink()
    frames, _, _ = CODE[server]
    result = hot.ordinary(*profiles, HIGH - LOW, frames)
    low, high = profiles
    result["total"] = (sum(high[0].values()) - sum(low[0].values())) / (HIGH - LOW)
    calls = {}
    for edge in {*low[1], *high[1]}:
        calls[edge] = (high[1].get(edge, 0) - low[1].get(edge, 0)) / (HIGH - LOW)
    result["allocator"] = {f"{hot.plain(a)} -> {hot.plain(b)}": round(rate, 2) for (a, b), rate in calls.items()
                           if rate >= 0.5 and ALLOCATOR.search(b)}
    costs = {}
    for profile, sign in ((high, 1), (low, -1)):
        for (function, _), count in profile[0].items():
            costs[hot.plain(function)] = costs.get(hot.plain(function), 0) + sign * count / (HIGH - LOW)
    result["costs"] = {name: round(cost) for name, cost in sorted(costs.items(), key=lambda item: -item[1])[:45]}
    return job, result


Path(sys.argv[4]).mkdir(exist_ok=True)
CODE = {server: hot.parse_code(subprocess.check_output(["objdump", "-d", "--no-show-raw-insn", server], text=True, errors="replace"))
        for server in sys.argv[1:3]}
jobs = [(server, name, repetition) for name in SHAPES for repetition in range(2) for server in sys.argv[1:3]]
with concurrent.futures.ThreadPoolExecutor(3) as pool:
    results = dict(pool.map(one, jobs))
print("| Shape | Instructions, base | Head | Change | All observed, base | Head | Code lines | Stack |\n|---|---:|---:|---:|---:|---:|---|---|")
for name in SHAPES:
    a, b = ([results[server, name, r] for r in range(2)] for server in sys.argv[1:3])
    pick = lambda rows, key: "/".join(f"{row[key]:.0f}" for row in rows)
    print(f"| {name} | {pick(a, 'instructions')} | {pick(b, 'instructions')} | {b[0]['instructions'] - a[0]['instructions']:+} | "
          f"{pick(a, 'total')} | {pick(b, 'total')} | {a[0]['code_lines']} → {b[0]['code_lines']} | {a[0]['stack_bytes']} → {b[0]['stack_bytes']} |")
for name in SHAPES:
    for label, server in zip(("base", "head"), sys.argv[1:3]):
        print(f"\n### {name}, {label}: calls per request\n")
        for edge, rate in sorted(results[server, name, 0]["allocator"].items()):
            print(f"- {rate} {edge}")
(Path(sys.argv[4]) / "counts.json").write_text(json.dumps({f"{Path(k[0]).name}:{k[1]}:{k[2]}": v for k, v in results.items()}, indent=1))

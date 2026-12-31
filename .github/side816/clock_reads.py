#!/usr/bin/env python3
"""Count the clock reads of one request. The runtime reads the clock in the vDSO, so no system call shows them.

Rule fixed before the run: the candidate removes 1.00 ± 0.05 reads per ordinary request on a completion listener.
"""
import itertools
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE), str(ROOT / "tools/hot-path")]
import costs
import hot_path

SYMBOL = "_clock_gettime"
SCRIPT = """BEGIN { printf("ready\\n"); }
uprobe:%s:_clock_gettime /pid == $1/ {
  @reads[tid == pid] = count();
  @callers[*uptr(reg("sp")) - reg("ip")] = count();
}
"""


def symbols(binary):
    rows = [line.split() for line in subprocess.check_output(["nm", binary], text=True).splitlines()]
    return sorted((int(row[0], 16), row[2]) for row in rows if len(row) == 3 and row[1] in "tT")


def under_load(binaries, output):
    places, rows = costs.placements(), []
    cells = [("base", [], cpus, clients) for cpus, clients in itertools.product(places, costs.CLIENTS)]
    cells += [(arm, ["--completion"], *cell) for cell in costs.PAIR_CELLS for arm in ("base", "candidate")]
    for repetition in range(2):
        for arm, options, cpus, clients in cells if repetition == 0 else cells[::-1]:
            script = output / f"{arm}.bt"
            script.write_text(SCRIPT % (binaries / arm))
            found = costs.sample(binaries / arm, options, places[cpus], clients, output,
                                 f"{arm}{''.join(options)}-{cpus}-{clients}-{repetition}", script)
            table = symbols(binaries / arm)
            start = next(address for address, name in table if name == SYMBOL)
            callers = {}
            for offset, count in found["maps"]["@callers"].items():
                name = max(row for row in table if row[0] <= start + int(offset))[1]
                callers[hot_path.plain(name)] = callers.get(hot_path.plain(name), 0) + count / found["requests"]
            reads = {key: count / found["requests"] for key, count in found["maps"]["@reads"].items()}
            rows.append(dict(arm=arm, options=options, cpus=cpus, clients=clients, repetition=repetition, reads=reads,
                             callers=callers, errors=found["errors"]))
            print("load", arm, *options, cpus, clients, repetition, f"reads {sum(reads.values()):.3f}",
                  {name: round(rate, 3) for name, rate in sorted(callers.items(), key=lambda item: -item[1]) if rate > 0.004}, flush=True)
    return rows


def emulated(binaries, loader, output):
    rows = []
    for repetition in range(3):
        for arm in ("base", "base-copy", "candidate"):
            profiles = []
            for requests in (hot_path.LOW, hot_path.HIGH):
                profile = output / f"{arm}-{requests}-{repetition}.callgrind"
                hot_path.emulate(binaries / arm, loader, "plaintext", requests, profile)
                profiles.append(hot_path.parse_counts(profile.read_text(errors="replace")))
            total = hot_path.HIGH - hot_path.LOW
            (low, low_edges), (high, high_edges) = profiles
            callers = {hot_path.plain(edge[0]): (count - low_edges.get(edge, 0)) / total
                       for edge, count in high_edges.items() if edge[1] == SYMBOL}
            ordinary = hot_path.ordinary(*profiles, total, {})
            rows.append(dict(arm=arm, repetition=repetition, callers=callers, instructions=ordinary["instructions"],
                             all_instructions=(sum(high.values()) - sum(low.values())) / total))
            print("callgrind", arm, repetition, f"reads {sum(callers.values()):.3f} instructions {ordinary['instructions']}",
                  {name: round(rate, 3) for name, rate in callers.items() if rate > 0.004}, flush=True)
    return rows


def main():
    mode, binaries, output = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    costs.CLIENT = binaries / "client"
    rows = under_load(binaries, output) if mode == "load" else emulated(binaries, Path(sys.argv[4]), output)
    (output / f"{mode}.json").write_text(json.dumps(rows, indent=1) + "\n")


main()

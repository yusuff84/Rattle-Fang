#!/usr/bin/env python3
"""Pool the descriptor table samples of several runners and apply the limits that were fixed before the run."""
import json
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pool import MIN_RUNNERS, T, interval  # noqa: E402
from pool_shared import MAX_SAME_RATE, MAX_SAME_TAIL, heading, line, middle, paired, shown, verdict  # noqa: E402

GAIN = -50.0            # Percent of the first P99 that must go, by the whole interval, with an enlarged client.
MAX_HARMED = 1          # Cells in which P99 may look higher, and the same for a lower rate, among those without an expected gain.
MIN_RESOLVED = 30       # Of these 36 cells, so many must have two equal copies, or nothing is said about harm.
MAX_START_MS = 0.1      # Later first answer of a process with one thread, for the whole interval of the runners.
MAX_START_THREADS_MS = 10.0  # The same with a second thread: one grace period.
MAX_RSS = 1.0           # Percent.
MAX_KERNEL_KIB = 24.0   # Kernel memory for each server.


def main():
    runners, startings, memories, traces, copies, failures, problems = [], [], [], [], [], [], []
    print("# Descriptor table at the start of the server, over all runners\n")
    for path in sorted(Path(sys.argv[1]).rglob("rows.json")):
        data = json.loads(path.read_text())
        rows, starting, memory = {}, {}, {}
        for row in data["rows"]:
            key = ("later" if row["burst"] else "first", row["client"], row["protocol"], row["budget"], row["sessions"], row["arm"])
            # One value for each process: the later bursts of one process are not independent.
            rows.setdefault(key, {}).setdefault(row["repetition"], []).append(row)
        for found in rows.values():
            for repetition, same in found.items():
                found[repetition] = {key: statistics.median(row[key] for row in same) for key, value in same[0].items() if isinstance(value, (int, float))}
        for row in data["starts"]:
            starting.setdefault((row["fixture"], row["arm"]), []).append(row)
        for row in data["memory"]:
            memory.setdefault(row["arm"], []).append(row)
        runners.append(rows)
        startings.append(starting)
        memories.append(memory)
        traces += [row for row in data["traces"] if row["burst"] == 0]
        copies += data["checks"].get("copies", [])
        failures += [f"{path.parent.name} {failure}" for failure in data["failures"]]
        print(f"- {path.parent.name}: {data['metadata']['cpu_model']}, kernel {data['metadata']['kernel']}, {len(data['failures'])} failed samples")
    print("\nChanges are in percent from unchanged Fang (A/A: to its second copy): geometric mean over the runners and its 95% interval.")
    places = sorted({key[:-1] for rows in runners for key in rows})
    gained = [place for place in places if place[:2] == ("first", "enlarged")]
    heading("First burst, client with an enlarged table", ["Protocol", "CPUs", "Sessions", "P99 µs: unchanged", "changed", "P99", "P99 A/A", "Rate", "Client CPU", "Gain"])
    for place in gained:
        change = paired(runners, place, "table", "base", "total_p99")
        enough = len(change) >= MIN_RUNNERS and interval(change)[2] < GAIN
        if not enough:
            problems.append(f"no gain shown in {place}")
        line(*place[2:], *(f"{middle(runners, place, arm, 'total_p99'):.0f}" for arm in ("base", "table")), shown(change),
             shown(paired(runners, place, "same", "base", "total_p99")), shown(paired(runners, place, "table", "base", "rate")),
             f"{middle(runners, place, 'table', 'client_cpu'):.0%}", "shown" if enough else "not shown")
    heading("Where no gain is expected", ["Burst", "Client", "Protocol", "CPUs", "Sessions", "P99 µs: unchanged", "changed", "P99", "P99 A/A", "P99 is", "Rate", "Rate A/A", "Rate is"])
    harmed, resolved = {"total_p99": [], "rate": []}, {"total_p99": 0, "rate": 0}
    for place in places:
        if place in gained:
            continue
        values = [f"{middle(runners, place, arm, 'total_p99'):.0f}" for arm in ("base", "table")]
        for key, worse in (("total_p99", "higher"), ("rate", "lower")):
            change, same = paired(runners, place, "table", "base", key), paired(runners, place, "same", "base", key)
            result = verdict(change, same, MAX_SAME_RATE if key == "rate" else MAX_SAME_TAIL)
            values += [shown(change), shown(same), result]
            resolved[key] += result in ("higher", "lower", "no difference shown")
            if result == worse:
                harmed[key].append(place)
        line(*place, *values)
    for key, found in harmed.items():
        if len(found) > MAX_HARMED:
            problems.append(f"{key} is worse in {len(found)} cells")
        if resolved[key] < MIN_RESOLVED:
            problems.append(f"{key} is resolved in only {resolved[key]} cells")

    def differences(parts, arm, key):
        """One difference for each runner, in the unit of the key, and its 95% interval."""
        values = [statistics.median(row[key] for row in part[arm]) - statistics.median(row[key] for row in part[base]) for part, base in parts]
        mean = statistics.mean(values)
        half = T[len(values) - 1] * statistics.stdev(values) / len(values) ** 0.5
        return mean, mean - half, mean + half

    heading("Start", ["Threads before", "Unchanged, first answer ms", "Changed", "Difference ms", "A/A ms"])
    for fixture, threads, limit in (("single", 1, MAX_START_MS), ("websocket", 2, MAX_START_THREADS_MS)):
        parts = [({arm: starting[fixture, arm] for arm in ("base", "same", "table")}, "base") for starting in startings if (fixture, "table") in starting]
        change = differences(parts, "table", "answer_ms")
        line(threads, *(f"{statistics.median(row['answer_ms'] for part, _ in parts for row in part[arm]):.2f}" for arm in ("base", "table")),
             *("{:+.2f} ({:+.2f} to {:+.2f})".format(*differences(parts, arm, "answer_ms")) for arm in ("table", "same")))
        if change[2] > limit:
            problems.append(f"the start with {threads} threads is {change[2]:.2f} ms later")
    heading("Memory for each server", ["Kind", "Unchanged KiB", "Changed KiB", "Difference KiB", "A/A KiB"])
    parts = [(memory, "base") for memory in memories if "table" in memory]
    for key in ("rss_kib", "kernel_kib", "slab_kib"):
        before = statistics.median(row[key] for part, _ in parts for row in part["base"])
        change = differences(parts, "table", key)
        line(key.removesuffix("_kib"), f"{before:.0f}", f"{statistics.median(row[key] for part, _ in parts for row in part['table']):.0f}",
             *("{:+.1f} ({:+.1f} to {:+.1f})".format(*differences(parts, arm, key)) for arm in ("table", "same")))
        if (key == "rss_kib" and change[2] > before * MAX_RSS / 100) or (key == "kernel_kib" and change[2] > MAX_KERNEL_KIB):
            problems.append(f"{key} grows by up to {change[2]:.1f}")
    heading("Grace periods of the server in the first burst, enlarged client, traced samples", ["Protocol", "CPUs", "Sessions", "Unchanged", "Changed: most in one burst", "Connections over 3 ms: unchanged", "changed"])
    for key in sorted({(row["protocol"], row["budget"], row["sessions"]) for row in traces}):
        arms = {arm: [row for row in traces if (row["protocol"], row["budget"], row["sessions"], row["arm"]) == (*key, arm)] for arm in ("base", "table")}
        if all(arms.values()):
            line(*key, statistics.median(row["server_graces"] for row in arms["base"]), max(row["server_graces"] for row in arms["table"]),
                 *(f"{sum(row['slow'] for row in arms[arm]) / sum(row['connections'] for row in arms[arm]):.1%}" for arm in ("base", "table")))
    heading("The copy of the listener at the start", ["Threads before", "Starts", "Closed by the next call", "Longest ms", "Median ms"])
    for threads in sorted({row["threads_before"] for row in copies}):
        found = [row for row in copies if row["threads_before"] == threads]
        line(threads, len(found), sum(row["closed_next"] for row in found), f"{max(row['ms'] for row in found):.2f}", f"{statistics.median(row['ms'] for row in found):.2f}")
    print("\n" + ("\n".join(f"Failed: {failure}" for failure in failures) or "No sample and no check failed."))
    if failures:
        problems.append("a sample or a check failed: read it before any conclusion")
    if len(runners) < MIN_RUNNERS:
        problems.append("too few runners")
    print("\n**Result: " + ("rejected: " + "; ".join(problems) if problems else "every limit is met") + ".**")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Pool the message latency samples of several runners and apply the limits that were fixed before the run."""
import json
import math
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pool import AGREEMENT, MAX_SAME_RATE, MIN_RATE, MIN_RUNNERS, interval  # noqa: E402

MAX_SAME_TAIL = 15.0     # Percent between two copies of one binary, P95 or P99.
MAX_UNORDERED = 0.001    # Share of the traced messages whose steps were not seen in order.
MIN_SHRINK = 0.5         # Share of the gap that must go when the client is preferred.


def shown(values):
    return "{:+.0f} ({:+.0f} to {:+.0f})".format(*interval(values)) if len(values) > 1 else "n/a"


def paired(runners, cell, arm, base, key):
    """One ratio for each runner: the median of its paired repetitions."""
    changes = []
    for rows in runners:
        old, new = rows.get((*cell, base), {}), rows.get((*cell, arm), {})
        found = [new[r][key] / old[r][key] for r in old if r in new and old[r].get(key) and new[r].get(key)]
        if found:
            changes.append(statistics.median(found))
    return changes


def middle(runners, cell, arm, key):
    values = [row[key] for rows in runners for row in rows.get((*cell, arm), {}).values() if row.get(key) is not None]
    return statistics.median(values) if values else math.nan


def verdict(change, same, limit):
    """Compare a change with the scatter of two copies of one binary."""
    if len(change) < MIN_RUNNERS or len(same) < MIN_RUNNERS:
        return "too few runners"
    mean, low, high = interval(change)
    same_mean, same_low, same_high = interval(same)
    if abs(same_mean) > limit:
        return "not resolved"
    agree = sum((value > 1) == (mean > 0) for value in change) / len(change)
    if low * high > 0 and abs(mean) > max(abs(same_low), abs(same_high)) and agree >= AGREEMENT:
        return "higher" if mean > 0 else "lower"
    return "no difference shown"


def heading(title, columns):
    print(f"\n## {title}\n\n| " + " | ".join(columns) + " |\n|" + " --- |" * len(columns))


def line(*values):
    print("| " + " | ".join(map(str, values)) + " |")


def main():
    runners, stages, failures = [], [], []
    print("# Message latency on four shared CPUs over all runners\n")
    for path in sorted(Path(sys.argv[1]).rglob("rows.json")):
        data = json.loads(path.read_text())
        rows, steps = {}, {}
        for row in data["rows"]:
            rows.setdefault((row["client"], row["traced"], row["load"], row["sessions"], row["arm"]), {})[row["repetition"]] = row
        for row in data["traces"]:
            steps.setdefault((row["client"], row["frame"], row["sessions"], row["arm"]), {})[row["repetition"]] = row
        runners.append(rows)
        stages.append(steps)
        failures += [f"{path.parent.name} {failure}" for failure in data["failures"]]
        print(f"- {path.parent.name}: {data['metadata']['cpu_model']}, kernel {data['metadata']['kernel']}, {len(data['failures'])} failed samples")
    print("\nChanges are in percent from Axum to Fang (A/A: from one copy of Fang to another): geometric mean over the runners and its 95% interval.")
    cells = sorted({key[:4] for rows in runners for key in rows}, key=lambda cell: (cell[0], cell[1], cell[2], cell[3]))
    heading("Latency without the trace", ["Client", "Load", "Sessions", "Fang ops/s", "Axum ops/s", "Rate", "Rate A/A", "Rate is", "Fang P95 µs", "Axum P95 µs", "P95", "P95 A/A", "P95 is",
                                          "Fang P99 µs", "Axum P99 µs", "P99", "P99 A/A", "P99 is"])
    for cell in cells:
        if cell[1]:
            continue
        short = [arm for arm in ("fang", "same", "axum") if " at " in cell[2] and
                 middle(runners, cell, arm, "rate") < MIN_RATE * int(cell[2].split(" at ")[1].removesuffix("/s"))]
        values = [cell[0], cell[2], cell[3], *(f"{middle(runners, cell, arm, 'rate'):.0f}" for arm in ("fang", "axum"))]
        for key, limit in (("rate", MAX_SAME_RATE), ("p95", MAX_SAME_TAIL), ("p99", MAX_SAME_TAIL)):
            change, same = paired(runners, cell, "fang", "axum", key), paired(runners, cell, "same", "fang", key)
            if key != "rate":
                values += [f"{middle(runners, cell, arm, key):.0f}" for arm in ("fang", "axum")]
            values += [shown(change), shown(same), "rate not met by " + ", ".join(short) if short else verdict(change, same, limit)]
        line(*values)
    heading("Steps of the traced messages", ["Client", "Frame", "Sessions", "Fang server part P99 µs", "Axum server part P99 µs", "Server part P99", "Server part A/A", "Server part is",
                                             "Fang client wait P99 µs", "Axum client wait P99 µs", "Client wait P99", "Client wait A/A", "Client wait is", "Unordered"])
    for cell in sorted({key[:3] for steps in stages for key in steps}):
        found = [row for steps in stages for key, rows in steps.items() if key[:3] == cell for row in rows.values()]
        unordered = sum(row["unordered"] for row in found) / sum(row["messages"] for row in found)
        values = list(cell)
        for key in ("server_p99", "wait_client_p99"):
            change, same = paired(stages, cell, "fang", "axum", key), paired(stages, cell, "same", "fang", key)
            values += [f"{middle(stages, cell, arm, key):.0f}" for arm in ("fang", "axum")]
            values += [shown(change), shown(same), verdict(change, same, MAX_SAME_TAIL) if unordered <= MAX_UNORDERED else "trace not valid"]
        line(*values, f"{unordered:.3%}")
    heading("Mean steps of the slowest messages, at least 1%, µs", ["Client", "Frame", "Sessions", "Server", "deliver", "wait for the server", "process", "return", "wait for the client"])
    for cell in sorted({key[:3] for steps in stages for key in steps}):
        for arm in ("fang", "axum"):
            line(*cell, arm, *(f"{middle(stages, cell, arm, 'slow_' + step):.0f}" for step in ("deliver", "wait_server", "process", "return", "wait_client")))
    heading("Cost of the trace", ["Client", "Load", "Sessions", "Fang rate", "Axum rate", "P99 gap without", "P99 gap with", "Same direction"])
    for client, traced, load, sessions in cells:
        if not traced:
            continue
        rates = []
        for arm in ("fang", "axum"):
            ratios = [statistics.median(row["rate"] for row in rows[client, True, load, sessions, arm].values()) /
                      statistics.median(row["rate"] for row in rows[client, False, load, sessions, arm].values())
                      for rows in runners if (client, True, load, sessions, arm) in rows and (client, False, load, sessions, arm) in rows]
            rates.append(shown(ratios))
        gaps = [paired(runners, (client, state, load, sessions), "fang", "axum", "p99") for state in (False, True)]
        same = all(gaps) and interval(gaps[0])[0] * interval(gaps[1])[0] > 0
        line(client, load, sessions, *rates, *map(shown, gaps), "yes" if same else "no")
    heading("Both servers at nice 10, Go client", ["Load", "Sessions", "Fang P99 µs", "Axum P99 µs", "P99 gap at nice 0", "P99 gap at nice 10", "Gap at nice 10 against nice 0", "Result"])
    for cell in cells:
        if cell[0] != "Go" or cell[1]:
            continue
        ratios, before, after = [], [], []
        for rows in runners:
            old, new = paired([rows], cell, "fang", "axum", "p99"), paired([rows], cell, "fang behind", "axum behind", "p99")
            if old and new:
                before += old
                after += new
                ratios.append(new[0] / old[0])
        result = "too few runners"
        if len(ratios) >= MIN_RUNNERS:
            _, _, high = interval(ratios)
            gap, left = (math.log1p(interval(values)[0] / 100) for values in (before, after))
            result = "no gap to explain" if interval(before)[1] <= 0 else "gap goes" if high < 0 and left <= (1 - MIN_SHRINK) * gap else "not shown to go"
        line(cell[2], cell[3], *(f"{middle(runners, cell, arm, 'p99'):.0f}" for arm in ("fang behind", "axum behind")), shown(before), shown(after), shown(ratios), result)
    print("\n" + ("\n".join(f"Failed: {failure}" for failure in failures) or "No sample failed."))


if __name__ == "__main__":
    main()

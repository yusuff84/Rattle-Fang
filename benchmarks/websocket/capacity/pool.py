#!/usr/bin/env python3
"""Pool the client capacity samples of several runners and apply the limits that were fixed before the run."""
import json
import math
from pathlib import Path
import statistics
import sys

# 97.5% quantiles of Student's t by degrees of freedom.
T = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228, 11: 2.201}
MIN_RUNNERS = 6
SERVER_BUSY = 0.95       # Without a rate, the server must use its CPUs.
CLIENT_BUDGET = 0.90     # At an offered rate, the client must not.
MAX_DROP = 2.0           # Percent of the rate that the added client work may cost. A client-limited cell loses about 4%.
MIN_RATE = 0.995         # Share of the offered rate.
MAX_MISSED = 0.001       # Share of the offered frames.
MAX_SAME_RATE = 3.0      # Percent between two copies of one binary, rate.
MAX_SAME_TAIL = 10.0     # Percent between two copies of one binary, P95 or P99, and for the half-width of its interval.
AGREEMENT = 0.75


def interval(values):
    """Geometric mean of the ratios of the runners and its 95% interval, as changes in percent."""
    logs = [math.log(value) for value in values]
    mean = statistics.mean(logs)
    half = T[len(logs) - 1] * statistics.stdev(logs) / math.sqrt(len(logs)) if len(logs) > 1 else math.inf
    return tuple(100 * math.expm1(value) for value in (mean, mean - half, min(mean + half, 700)))


def paired(runners, load, sessions, arm, base, key, base_load=None):
    """One value for each runner: the median of the paired ratios."""
    changes = []
    for rows in runners:
        old, new = rows.get((base_load or load, sessions, base), {}), rows.get((load, sessions, arm), {})
        found = [new[r][key] / old[r][key] for r in old if r in new and old[r][key]]
        if found:
            changes.append(statistics.median(found))
    return changes


def shown(change):
    return "{:+.1f} ({:+.1f} to {:+.1f})".format(*interval(change))


def middle(runners, load, sessions, arm, key):
    return statistics.median(row[key] for rows in runners for row in rows.get((load, sessions, arm), {}).values())


def differs(change, same):
    mean, low, high = interval(change)
    agree = sum((value > 1) == (mean > 0) for value in change) / len(change)
    return low * high > 0 and abs(mean) > abs(interval(same)[0]) and agree >= AGREEMENT


def tail(name, change, same):
    mean, low, high = interval(same)
    if abs(mean) > MAX_SAME_TAIL or (high - low) / 2 > MAX_SAME_TAIL:
        return f"{name} not resolved"
    return f"{name} differs" if differs(change, same) else f"{name}: no difference shown"


def main():
    runners, failures = [], []
    print("# Client capacity over all runners\n")
    for path in map(Path, sys.argv[1:]):
        data = json.loads(path.read_text())
        rows = {}
        for row in data["rows"]:
            rows.setdefault((row["load"], row["sessions"], row["arm"]), {})[row["repetition"]] = row
        runners.append(rows)
        failures += data["failures"]
        print(f"- {path.parent.name}: {data['metadata']['cpu_model']}, kernel {data['metadata']['kernel']}, {len(data['failures'])} failed samples")
    if len(runners) < MIN_RUNNERS:
        print(f"\nOnly {len(runners)} runners: no conclusion.")
    loads = sorted({load for rows in runners for load, _, _ in rows})
    counts = sorted({sessions for rows in runners for _, sessions, _ in rows})
    spun = next(load for load in loads if load.endswith(" ns"))
    # The client is not the limit of an arm if more client work does not lower its rate.
    print("\n## Is the native client the limit?\n\n| Sessions | Server | server CPU | client CPU | client CPU with more work | Rate with more work % | Qualified |"
          "\n| ---: | --- | ---: | ---: | ---: | --- | --- |")
    qualified = {}
    for sessions in counts:
        for arm in ("fang", "same", "axum", "gin"):
            drop = paired(runners, spun, sessions, arm, arm, "rate", "text")
            _, low, _ = interval(drop)
            busy = middle(runners, "text", sessions, arm, "server_cpu")
            qualified[sessions, arm] = busy >= SERVER_BUSY and low > -MAX_DROP
            print(f"| {sessions} | {arm} | {busy:.1%} | {middle(runners, 'text', sessions, arm, 'client_cpu'):.1%} | "
                  f"{middle(runners, spun, sessions, arm, 'client_cpu'):.1%} | {shown(drop)} | {'yes' if qualified[sessions, arm] else 'no'} |")
    print("\n## Fang against Axum\n\nChanges in percent from Axum to Fang, and between two copies of Fang. Geometric mean over the runners with its 95% interval.\n\n"
          "| Load | Sessions | Fang ops/s | Axum ops/s | Rate | Rate, two copies | P95 | P95, two copies | Fang P99 µs | Axum P99 µs | P99 | P99, two copies | Server CPU per op | Result |"
          "\n| --- | ---: | ---: | ---: | --- | --- | --- | --- | ---: | ---: | --- | --- | --- | --- |")
    for load in loads:
        if load == spun:
            continue
        native = not load.startswith("Go")
        for sessions in counts:
            rate = paired(runners, load, sessions, "fang", "axum", "rate")
            p99 = paired(runners, load, sessions, "fang", "axum", "p99")
            p95 = paired(runners, load, sessions, "fang", "axum", "p95")
            cpu = paired(runners, load, sessions, "fang", "axum", "server_us")
            same_rate = paired(runners, load, sessions, "same", "fang", "rate") if native else []
            same_p99 = paired(runners, load, sessions, "same", "fang", "p99") if native else []
            same_p95 = paired(runners, load, sessions, "same", "fang", "p95") if native else []
            reasons = []
            arms = ("fang", "same", "axum") if native else ("fang", "axum")
            client = max(middle(runners, load, sessions, arm, "client_cpu") for arm in arms)
            if " at " in load:
                offered = int(load.split(" at ")[1].removesuffix("/s"))
                if client >= CLIENT_BUDGET:
                    reasons.append("client CPU")
                if min(middle(runners, load, sessions, arm, "rate") for arm in arms) < MIN_RATE * offered:
                    reasons.append("rate not met")
                if max(middle(runners, load, sessions, arm, "missed") / (middle(runners, load, sessions, arm, "rate") or 1) for arm in arms) > MAX_MISSED:
                    reasons.append("missed frames")
            elif native:
                bound = max(middle(runners, spun, sessions, arm, "client_cpu") for arm in arms)
                if not all(qualified[sessions, arm] for arm in arms) or client > bound:
                    reasons.append("client not excluded")
            elif client >= CLIENT_BUDGET:
                reasons.append("client CPU")
            if native and abs(interval(same_rate)[0]) > MAX_SAME_RATE:
                reasons.append("two copies differ in rate")
            if len(runners) < MIN_RUNNERS:
                reasons.append("too few runners")
            if reasons:
                verdict = "unqualified: " + ", ".join(reasons)
            elif not native:
                verdict = "control"
            else:
                parts = []
                if " at " not in load:
                    parts.append(("rate differs" if differs(rate, same_rate) else "rate: no difference shown"))
                parts += [tail("P95", p95, same_p95), tail("P99", p99, same_p99)]
                verdict = ", ".join(parts)
            cells = [f"{middle(runners, load, sessions, arm, 'rate'):.0f}" for arm in ("fang", "axum")]
            tails = [f"{middle(runners, load, sessions, arm, 'p99'):.0f}" for arm in ("fang", "axum")]
            print(f"| {load} | {sessions} | {cells[0]} | {cells[1]} | {shown(rate)} | {shown(same_rate) if native else 'n/a'} | {shown(p95)} | {shown(same_p95) if native else 'n/a'} | {tails[0]} | {tails[1]} | "
                  f"{shown(p99)} | {shown(same_p99) if native else 'n/a'} | {shown(cpu)} | {verdict} |")
    print("\n" + ("\n".join(f"Failed: {failure}" for failure in failures) or "No sample failed."))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Pool the upgrade samples of several runners and apply the limits that were fixed before the run."""
import json
import math
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pool import MIN_RUNNERS, interval  # noqa: E402
from pool_shared import MAX_SAME_RATE, MAX_SAME_TAIL, heading, line, middle, paired, shown, verdict  # noqa: E402
from upgrade import ARMS, STAGES, TABLES  # noqa: E402

CAUSE = -50.0           # Percent of P99 that must go, by the whole interval, before the tables count as its main cause.
CLIENT_BUDGET = 0.90    # Share of its CPUs above which the client limits the rate.
MAX_UNORDERED = 0.01


def main():
    runners, stages, failures = [], [], []
    print("# WebSocket upgrades over all runners\n")
    for path in sorted(Path(sys.argv[1]).rglob("rows.json")):
        data = json.loads(path.read_text())
        rows, steps = {}, {}
        for row in data["rows"]:
            burst = "first" if row["burst"] == 0 else "later"
            # One value for each process: the later bursts of one process are not independent.
            rows.setdefault((row["budget"], row["sessions"], burst, row["table"], row["arm"]), {}).setdefault(row["repetition"], []).append(row)
        for found in rows.values():
            for repetition, same in found.items():
                found[repetition] = {key: statistics.median(row[key] for row in same) for key, value in same[0].items() if isinstance(value, (int, float))}
        for row in data["traces"]:
            burst = "first" if row["burst"] == 0 else "later"
            steps.setdefault((row["budget"], row["sessions"], burst, row["table"], row["arm"]), []).append(row)
        runners.append(rows)
        stages.append(steps)
        failures += [f"{path.parent.name} {failure}" for failure in data["failures"]]
        print(f"- {path.parent.name}: {data['metadata']['cpu_model']}, kernel {data['metadata']['kernel']}, {len(data['failures'])} failed samples")
    places = sorted({key[:2] for rows in runners for key in rows})
    print("\nChanges are in percent: geometric mean over the runners and its 95% interval.")
    heading("First burst: P99 with enlarged descriptor tables against the same server without", [
        "CPUs", "Sessions", "Server", "P99 µs: neither", "client", "server", "both", "later bursts", "Client only", "Server only", "Both", "Both is"])
    for place in places:
        for arm in ARMS:
            changes = {}
            for table in TABLES[1:]:
                # Compare two tables of one server: put them where paired() expects two servers.
                moved = [{("x", name): rows.get((*place, "first", key, arm), {}) for name, key in (("old", "neither"), ("new", table))} for rows in runners]
                changes[table] = paired(moved, ("x",), "new", "old", "total_p99")
            values = [f"{middle(runners, (*place, 'first', table), arm, 'total_p99'):.0f}" for table in TABLES]
            values.append(f"{middle(runners, (*place, 'later', 'neither'), arm, 'total_p99'):.0f}")
            result = "too few runners" if len(changes["both"]) < MIN_RUNNERS else "main cause" if interval(changes["both"])[2] < CAUSE else "not shown"
            line(*place, arm, *values, *(shown(changes[table]) for table in TABLES[1:]), result)
    for other in ("axum", "gin"):
        heading(f"Fang against {other}", ["CPUs", "Sessions", "Burst", "Tables", "Fang/s", f"{other}/s", "Rate", "Rate A/A", "Rate is", "P95", "P95 A/A", "P95 is",
                                         "Fang P99 µs", f"{other} P99 µs", "P99", "P99 A/A", "P99 is", "Client CPU"])
        for burst, table in (("first", "neither"), ("first", "both"), ("later", "neither")):
            for place in places:
                cell = (*place, burst, table)
                values = [f"{middle(runners, cell, arm, 'rate'):.0f}" for arm in ("fang", other)]
                client = max(middle(runners, cell, arm, "client_cpu") for arm in ("fang", "same", other))
                for key in ("rate", "total_p95", "total_p99"):
                    change, same = paired(runners, cell, "fang", other, key), paired(runners, cell, "same", "fang", key)
                    if key == "total_p99":
                        values += [f"{middle(runners, cell, arm, key):.0f}" for arm in ("fang", other)]
                    limited = key == "rate" and place[0] != "shared" and client >= CLIENT_BUDGET
                    values += [shown(change), shown(same), "client-limited" if limited else verdict(change, same, MAX_SAME_RATE if key == "rate" else MAX_SAME_TAIL)]
                line(*cell, *values, f"{client:.0%}")
    heading("CPU of the first burst", ["CPUs", "Sessions", "Tables", "Server", "server CPU", "client CPU", "server µs", "client µs", "server queue µs", "client queue µs"])
    for place in places:
        for table in ("neither", "both"):
            for arm in ARMS:
                cell = (*place, "first", table)
                line(*place, table, arm, *(f"{middle(runners, cell, arm, key):.0%}" for key in ("server_cpu", "client_cpu")),
                     *(f"{middle(runners, cell, arm, key):.1f}" for key in ("server_us", "client_us", "server_wait_us", "client_wait_us")))
    heading("Stages in the server, traced samples, P50 / P99 µs, and the mean for connections slower than 3 ms", [
        "CPUs", "Sessions", "Burst", "Tables", "Server", "Connections", *STAGES, "Slow", *("slow " + stage for stage in STAGES),
        "Grace periods: server", "client", "Unordered"])
    for key in sorted({key for steps in stages for key in steps}):
        found = [row for steps in stages for row in steps.get(key, [])]

        def value(name, form=".0f"):
            if key[-1] == "axum" and name.startswith(("register", "slow_register")):
                return "n/a"
            numbers = [row[name] for row in found if row[name] is not None]
            return format(statistics.median(numbers), form) if numbers else "n/a"

        connections = sum(row["connections"] for row in found)
        unordered = sum(row["unordered"] for row in found) / connections
        line(*key, f"{connections / sum(row['expected'] for row in found):.0%}", *(f"{value(stage + '_p50')} / {value(stage + '_p99')}" for stage in STAGES),
             f"{sum(row['slow'] for row in found) / connections:.1%}", *(value("slow_" + stage) for stage in STAGES),
             value("server_graces"), value("client_graces"), f"{unordered:.2%}{' trace not valid' if unordered > MAX_UNORDERED else ''}")
    print("\n" + ("\n".join(f"Failed: {failure}" for failure in failures) or "No sample failed."))


if __name__ == "__main__":
    main()

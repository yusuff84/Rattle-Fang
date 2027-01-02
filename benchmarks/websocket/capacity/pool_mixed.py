#!/usr/bin/env python3
"""Pool the samples of HTTP next to WebSocket over several runners and apply the limits that were fixed before the run."""
import json
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pool import CLIENT_BUDGET, MAX_DROP, MAX_MISSED, MIN_RATE, MIN_RUNNERS, interval  # noqa: E402
from pool_shared import MAX_SAME_RATE, MAX_SAME_TAIL, heading, line, middle, paired, verdict  # noqa: E402

MAX_COST = 5.0           # Percent of the HTTP rate that idle sessions may cost, for the whole interval.
MAX_SLOWER = 1           # Cells with the same constant load in which one latency of Fang may look higher than that of Axum.
MIN_RESOLVED = 9         # Of the 12 cells of each latency, so many must be resolved, or nothing is said about it.
TAILS = ("http_p95", "http_p99", "message_p95", "message_p99")


def shown(values):
    return "{:+.1f} ({:+.1f} to {:+.1f})".format(*interval(values)) if len(values) > 1 else "n/a"


def between(runners, arm, old, new, key):
    """One ratio for each runner between two loads of one server: the median of its paired repetitions."""
    changes = []
    for rows in runners:
        before, after = rows.get((*old, arm), {}), rows.get((*new, arm), {})
        found = [after[r][key] / before[r][key] for r in before if r in after and before[r].get(key) and after[r].get(key)]
        if found:
            changes.append(statistics.median(found))
    return changes


def unqualified(runners, cell, offered, rate):
    """Say why a cell with a constant load cannot compare the servers."""
    reasons = []
    for arm in ("fang", "same", "axum"):
        if middle(runners, cell, arm, "client_cpu") > CLIENT_BUDGET:
            reasons.append(f"client limited with {arm}")
        for key, wanted in (("http", offered.get(cell[1].removesuffix("@"))), ("message", rate if cell[3] in ("active", "few") else None)):
            if wanted and (middle(runners, cell, arm, key + "_rate") < MIN_RATE * wanted or middle(runners, cell, arm, "http_missed" if key == "http" else "missed") > MAX_MISSED):
                reasons.append(f"{key} rate not met by {arm}")
    return ", ".join(reasons)


def main():
    runners, failures, problems = [], [], []
    print("# HTTP next to WebSocket over all runners\n")
    for path in sorted(Path(sys.argv[1]).rglob("rows.json")):
        data = json.loads(path.read_text())
        rows = {}
        for row in data["rows"]:
            rows.setdefault((row["budget"], row["http"], row["sessions"], row["messages"], row["arm"]), {})[row["repetition"]] = row
        runners.append(rows)
        offered, rate = data["metadata"]["offered"], data["metadata"]["rate"]
        failures += [f"{path.parent.name} {failure}" for failure in data["failures"]]
        print(f"- {path.parent.name}: {data['metadata']['cpu_model']}, kernel {data['metadata']['kernel']}, {len(data['failures'])} failed samples")
    print("\nChanges are in percent: geometric mean over the runners and its 95% interval. Fang against Axum unless a column says otherwise; A/A is between two copies of Fang.")
    cells = sorted({key[:4] for rows in runners for key in rows})

    def compare(cell, key, limit):
        change, same = paired(runners, cell, "fang", "axum", key), paired(runners, cell, "same", "fang", key)
        return change, same, verdict(change, same, limit)

    heading("1. HTTP next to idle sessions, against HTTP alone", ["CPUs", "HTTP", "Sessions", "Fang rate", "Axum rate", "Gin rate", "Fang P99", "Axum P99", "Fang"])
    for cell in cells:
        budget, http, sessions, kind = cell
        if kind != "idle" or http.endswith("@"):
            continue
        alone = (budget, http, 0, "none")
        rates = {arm: between(runners, arm, alone, cell, "http_rate") for arm in ("fang", "axum", "gin")}
        low = interval(rates["fang"])[1] if len(rates["fang"]) >= MIN_RUNNERS else -100
        result = f"costs less than {MAX_COST:.0f}%" if low > -MAX_COST else "not shown to be free"
        if low <= -MAX_COST:
            problems.append(f"idle sessions are not shown to be free in {cell}")
        line(budget, http, sessions, *map(shown, rates.values()), *(shown(between(runners, arm, alone, cell, "http_p99")) for arm in ("fang", "axum")), result)

    heading("2. Highest HTTP rate", ["CPUs", "HTTP", "Sessions", "Messages", "Fang/s", "Axum/s", "Gin/s", "Rate", "Rate A/A", "Rate is", "Server CPU: Fang", "Axum", "Client CPU: Fang", "Axum"])
    lower = []
    for cell in cells:
        if cell[1] == "off" or cell[1][-1] in "@+":
            continue
        change, same, result = compare(cell, "http_rate", MAX_SAME_RATE)
        if result == "lower" and cell[0] != "split_1_2":
            lower.append(cell)
        line(*cell, *(f"{middle(runners, cell, arm, 'http_rate'):.0f}" for arm in ("fang", "axum", "gin")), shown(change), shown(same), result,
             *(f"{middle(runners, cell, arm, key):.0%}" for key in ("server_cpu", "client_cpu") for arm in ("fang", "axum")))

    heading("3. Is the client the limit: HTTP rate with added client work", ["CPUs", "HTTP", "Sessions", "Messages", "Fang", "Axum", "Client"])
    limited = set()
    for cell in cells:
        if not cell[1].endswith("+") or cell[0] == "shared":
            continue
        plain = (cell[0], cell[1][:-1], *cell[2:])
        drops = [between(runners, arm, plain, cell, "http_rate") for arm in ("fang", "axum")]
        is_limit = any(len(drop) >= MIN_RUNNERS and interval(drop)[2] < 0 and interval(drop)[0] < -MAX_DROP for drop in drops)
        if is_limit:
            limited.add(plain[:2])
        line(*plain, *map(shown, drops), "is the limit" if is_limit else "not shown to be the limit")

    heading("4. The same constant load for every server", ["CPUs", "HTTP", "Sessions", "Messages", "Latency", "Fang µs", "Axum µs", "Gin µs", "Change", "A/A", "Fang is", "Server CPU: Fang", "Axum"])
    slower, resolved = {key: [] for key in TAILS}, {key: 0 for key in TAILS}
    for cell in cells:
        if not cell[1].endswith("@"):
            continue
        reason = unqualified(runners, cell, offered, rate)
        for key in ("http_p50", "http_p95", "http_p99", "message_p50", "message_p95", "message_p99"):
            if key.startswith("message") and cell[3] not in ("active", "few"):
                continue
            change, same, result = compare(cell, key, MAX_SAME_TAIL)
            if reason:
                result = reason
            elif cell[3] == "active" and key in slower and cell[0] in ("shared", "split_2_2"):
                resolved[key] += result in ("higher", "lower", "no difference shown")
                if result == "higher":
                    slower[key].append(cell)
            line(*cell, key.replace("_", " ").upper().replace("MESSAGE", "message"), *(f"{middle(runners, cell, arm, key):.0f}" for arm in ("fang", "axum", "gin")), shown(change), shown(same), result,
                 *(f"{middle(runners, cell, arm, 'server_cpu'):.0%}" for arm in ("fang", "axum")))

    heading("5. What one workload costs the other at a constant load", ["CPUs", "HTTP", "Sessions", "Latency", "Against", "Fang", "Axum"])
    for cell in cells:
        budget, http, sessions, kind = cell
        if kind != "active" or not http.endswith("@"):
            continue
        for key, old, name in (("http_p50", (budget, http, 0, "none"), "HTTP alone"), ("http_p99", (budget, http, 0, "none"), "HTTP alone"),
                               ("message_p50", (budget, "off", sessions, kind), "messages alone"), ("message_p99", (budget, "off", sessions, kind), "messages alone")):
            line(budget, http, sessions, key.replace("_", " "), name, *(shown(between(runners, arm, old, cell, key)) for arm in ("fang", "axum")))

    heading("6. Messages next to the highest HTTP rate, no ranking", ["CPUs", "HTTP", "Sessions", "Messages", "Message P99 µs: Fang", "Axum", "Gin", "Missed: Fang", "Axum", "Client CPU: Fang", "Axum"])
    for cell in cells:
        if cell[3] not in ("active", "few") or cell[1] not in ("close", "keep"):
            continue
        line(*cell, *(f"{middle(runners, cell, arm, 'message_p99'):.0f}" for arm in ("fang", "axum", "gin")), *(f"{middle(runners, cell, arm, 'missed'):.2%}" for arm in ("fang", "axum")),
             *(f"{middle(runners, cell, arm, 'client_cpu'):.0%}" for arm in ("fang", "axum")))

    print("\n## Conclusions by the limits\n")
    print("- Idle sessions: " + ("; ".join(problems) if problems else f"they cost Fang less than {MAX_COST:.0f}% of its HTTP rate everywhere") + ".")
    for cell in lower:
        # The server alone decides the rate with one CPU for it and two for the client.
        alone = ("split_1_2", cell[1], min(cell[2], 256) and 256, "active" if cell[3] == "few" else cell[3])
        spare = alone in cells and max(middle(runners, alone, arm, "client_cpu") for arm in ("fang", "axum")) <= CLIENT_BUDGET
        result = compare(alone, "http_rate", MAX_SAME_RATE)[2] if spare else "not measured with a spare client"
        cause = "the server" if result == "lower" else "the client" if cell[:2] in limited and result in ("higher", "no difference shown") else "not separated"
        print(f"- Lower HTTP rate than Axum in {cell}: client {'is the limit' if cell[:2] in limited else 'not shown to be the limit'}; one server CPU: {result}. Cause: {cause}.")
    if not lower:
        print("- No cell has a lower HTTP rate than Axum.")
    for key in TAILS:
        text = f"{len(slower[key])} of 12 cells higher, {resolved[key]} resolved"
        result = "remaining server contention" if len(slower[key]) > MAX_SLOWER else "no contention shown" if resolved[key] >= MIN_RESOLVED else "not resolved"
        print(f"- {key.replace('_', ' ')} at the same constant load: {text}: {result}. {slower[key] or ''}")
    print("\n" + ("\n".join(f"Failed: {failure}" for failure in failures) or "No sample failed."))
    if len(runners) < MIN_RUNNERS:
        print(f"\nOnly {len(runners)} runners: no conclusion.")


if __name__ == "__main__":
    main()

"""Apply the limits of the plan in #827 to the results of repeat827.py.

A repetition gives one ratio of two servers: the geometric mean of the two copies of each. A runner counts with the median of its
repetitions, and the 95% interval is Student's t over the runners. Two copies of one file show the noise.
A limit holds if the whole interval is inside, and otherwise it fails. If the two copies of one server differ too much, the largest difference
that their interval contains is added on both sides: the limit holds or fails only if this changes nothing, and otherwise it stays open.
It also stays open if more than 5% of the samples of one of the two servers in one of its cells failed or missed their rate.
A limit for a mean could hide a loss in one cell. So each limit in percent also applies to every single cell: it fails if the whole interval of a cell is beyond it.
All limits of a part stay open if its logs are not complete: each runner once, with the programs of the plan, each cell and each repetition.
A known loss has no limit.
Arguments: files with the JSON lines of one runner each."""
import collections, json, math, statistics, sys, types
from pathlib import Path

T95 = [12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069]
# From benchmarks/apart.py.
SAME_BINARY_CHANGE, SAME_BINARY_HALF_WIDTH, LIMITED_SAMPLES, LATE_CHANGE, LATE_INTERVALS, AGREEING_RUNNERS = 5.0, 10.0, 0.05, 10.0, 0.5, 0.75
NAMES = {"release": "release", "first": "step 1", "both": "both steps", "axum": "Axum"}
CPUS = {"one": "One server CPU", "two": "Two server CPUs", "three": "Three server CPUs", "four": "Four shared CPUs"}
P99, P999, P50, CPU, MEMORY = "server_p99_us", "server_p99.9_us", "server_p50_us", "server_cpu_us_per_request", "server_peak_rss_mib"
SEEN_P50, SEEN_P99, SCHEDULED = "latency_p50_us", "latency_p99_us", "scheduled_p99_us"  # What the client sees, and the same without its own delays.
CLIENT = "client_cpu_us_per_request"
COLUMNS = ((P50, "P50"), ("server_p95_us", "P95"), (P99, "P99"), (P999, "P99.9"), (CPU, "CPU"), (SCHEDULED, "P99 scheduled"), (SEEN_P50, "P50 end to end"), (SEEN_P99, "P99 end to end"), ("latency_p99.9_us", "P99.9 end to end"), (CLIENT, "CPU of the client"), ("server_switches_per_request", "switches"))
ORDINARY = ("reused", "new", "sleeping")


def interval(values):
    if len(values) < 2:
        return None
    mean, half = statistics.fmean(values), T95[min(len(values) - 2, len(T95) - 1)] * statistics.stdev(values) / math.sqrt(len(values))
    return tuple(100 * math.expm1(value) for value in (mean, mean - half, mean + half))


def show(found):
    return "n/a" if found is None else f"{found[0]:+.1f} ({found[1]:+.1f} to {found[2]:+.1f})"


class Runner:
    def __init__(self, path):
        text = Path(path).read_text(errors="replace").splitlines()
        rows = [json.loads(line) for line in text if line.startswith('{"kind"')]
        self.name = Path(path).stem
        self.model = next((line.split(":", 1)[1].strip() for line in text if line.startswith("model name")), "?")
        places = next((row for row in rows if row["kind"] == "places"), {})
        self.part, self.number, self.release = places.get("part"), places.get("runner"), places.get("kernel", "7.0")
        self.kernel = "6.8" if self.release.startswith("6.") else "7.0"  # The older system and the current one.
        self.programs = places.get("binaries", {})
        self.binaries = {name: value for name, value in places.get("binaries", {}).items() if not name.endswith("-copy")}
        self.end = next((row for row in rows if row["kind"] == "end"), None)
        self.rows = [row for row in rows if row["kind"] in ("sample", "capacity")]
        self.table = {}
        for row in self.rows:
            if row["status"] == "passed":
                self.table.setdefault(key(row), {}).setdefault((row["server"], row["copy"]), {})[row["repetition"]] = row

    def value(self, cell, server, copy, repetition, metric):
        row = self.table.get(cell, {}).get((server, copy), {}).get(repetition)
        found = row.get(metric) if row else None
        return math.log(found) if found else None

    def change(self, cell, one, other, metric):
        """The log ratio of two servers, each (name, copy). A copy of None means the geometric mean of both copies."""
        repetitions = {repetition for rows in self.table.get(cell, {}).values() for repetition in rows}
        found = []
        for repetition in repetitions:
            pair = []
            for name, copy in (one, other):
                values = [self.value(cell, name, which, repetition, metric) for which in ((False, True) if copy is None else (copy,))]
                if None not in values:
                    pair.append(statistics.fmean(values))
            if len(pair) == 2:
                found.append(pair[0] - pair[1])
        return statistics.median(found) if found else None

    def level(self, cell, server, metric):
        values = [row[metric] for copy in (False, True) for row in self.table.get(cell, {}).get((server, copy), {}).values() if row.get(metric)]
        return statistics.median(values) if values else None


def key(row):
    return row["kind"], row["group"], row["clients"], row["share"], row["mode"], row["polls"], row["side"]


def title(cell):
    _, group, clients, share, mode, polls, side = cell
    return " ".join(str(part) for part in (group, clients, f"{share}%" if share else "", "new" if mode == "new-tcp" else "", "" if polls else "sleeps", side or "") if part)


def over(runners, get):
    return interval([value for runner in runners if (value := get(runner)) is not None])


def valid(runners, cell, pair):
    """Why a cell is open for the comparison of two servers, or nothing. The limits are those of benchmarks/apart.py."""
    reasons = []
    for server in pair:
        found = over(runners, lambda runner: runner.change(cell, (server, True), (server, False), P99))
        if found is None or (found[2] - found[1]) / 2 > SAME_BINARY_HALF_WIDTH:
            reasons.append(f"copies of {NAMES[server]} ±{(found[2] - found[1]) / 2:.0f}" if found else f"no copies of {server}")
    rows = [row for runner in runners for row in runner.rows if key(row) == cell]
    limited = sum(row["status"] != "passed" or not row["rate_met"] or "late-sends" in (row["client_limits"] or []) for row in rows)
    if limited > LIMITED_SAMPLES * len(rows):
        reasons.append(f"client in {limited} of {len(rows)}")
    rate = statistics.median(row["rate"] for row in rows)
    late = over(runners, lambda runner: runner.change(cell, (pair[0], None), (pair[1], None), "late_p99_us"))
    levels = [[value for runner in runners if (value := runner.level(cell, server, "late_p99_us")) is not None] for server in pair]
    if late and all(levels) and abs(late[0]) > LATE_CHANGE and not late[1] <= 0 <= late[2] and abs(statistics.median(levels[0]) - statistics.median(levels[1])) > LATE_INTERVALS * 1e6 / rate:
        reasons.append(f"late sends {late[0]:+.0f}%")
    values = [value for runner in runners if (value := runner.change(cell, (pair[0], None), (pair[1], None), P99)) is not None]
    found = interval(values)
    if found and not found[1] <= 0 <= found[2] and agreeing(values, found[0]) < AGREEING_RUNNERS:
        reasons.append(f"{100 * agreeing(values, found[0]):.0f}% of the runners agree")
    return reasons


def bad(runners, cell, server, counts_rate=True):
    """The share of the samples of a server in a cell that failed or missed their rate. Without them, a limit could hold because nothing is left to compare."""
    rows = [row for runner in runners for row in runner.rows if key(row) == cell and row["server"] == server]
    return sum(row["status"] != "passed" or (counts_rate and not row.get("rate_met", True)) for row in rows) / len(rows) if rows else 1.0


def agreeing(values, mean):
    """The share of the runners whose change has the direction of the mean."""
    return sum(value * mean > 0 for value in values) / len(values)


def copies(cells, servers, metric=P99):
    """The second copy against the first one, over the cells and the servers."""
    def get(runner):
        values = [value for cell in cells for server in servers if (value := runner.change(cell, (server, True), (server, False), metric)) is not None]
        return statistics.fmean(values) if values else None
    return get


def mean(cells, one, other, metric):
    def get(runner):
        values = [value for cell in cells if (value := runner.change(cell, (one, None), (other, None), metric)) is not None]
        return statistics.fmean(values) if values else None
    return get


def highest(one, other, metric):
    """The highest value of one server, as (name, copy), on a runner against that of the other one, over the cells that both serve. A single peak
    says little: Linux maps more or fewer pages of the program file at once, so it is between 2.3 and 3.9 MiB for the same file."""
    def get(runner):
        shared = [table for cell, table in runner.table.items() if cell[0] == "sample" and {one[0], other[0]} <= {name for name, _ in table}]
        found = [max((row[metric] for table in shared for (name, copy), rows in table.items() if name == server and which in (None, copy) for row in rows.values() if row.get(metric)), default=None) for server, which in (one, other)]
        return math.log(found[0] / found[1]) if all(found) else None
    return get


# How far the two copies of a server may differ in the mean, in percent, and half the width of this interval, in points.
# In the trials, copies differ much less in the last three than in P99, and their limits are 2% to 5%.
NOISE = {P999: (10.0, 20.0), MEMORY: (0.5, 0.5), CPU: (1.0, 2.0), SEEN_P50: (1.0, 2.0), "rps": (1.0, 2.0)}
HOLDS, FAILS, OPEN, KNOWN = "holds", "FAILS", "open ", "known"


def log(percent):
    return math.log1p(percent / 100)


def noise(same, metric):
    """What the difference of the copies can add to a result, or 0 if they are close enough. same: the interval between the two copies of each server."""
    most, width = NOISE.get(metric, (SAME_BINARY_CHANGE, SAME_BINARY_HALF_WIDTH))
    is_loud = any(abs(mean) > most or (upper - lower) / 2 > width for mean, lower, upper in same)
    return max(abs(log(bound)) for _, *bounds in same for bound in bounds) if is_loud else 0.0


def decide(found, same, low=None, high=None, metric=P99):
    """Whether an interval is inside its limits."""
    if found is None or None in same:
        return OPEN
    extra = noise(same, metric)
    beyond = max(([] if high is None else [log(found[2]) - log(high)]) + ([] if low is None else [log(low) - log(found[1])]))
    return HOLDS if beyond + extra < 0 else FAILS if beyond - extra >= 0 else OPEN


def decide_cell(found, same, low=None, high=None, metric=P99):
    """Whether a single cell is clearly worse than its limit: then the whole interval is outside."""
    if found is None or None in same:
        return OPEN
    extra = noise(same, metric)
    beyond = max(([] if high is None else [log(found[1]) - log(high)]) + ([] if low is None else [log(low) - log(found[2])]))
    return FAILS if beyond - extra > 0 else HOLDS if beyond + extra <= 0 else OPEN


def limits(part, kernel, candidate, group, samples, free):
    """The limits of the plan for one candidate against the release. The whole 95% interval of the mean over the cells has to be inside."""
    pair, result = (candidate, "release"), []
    counted = [cell for cell in samples if not valid(group, cell, pair)]
    broken = {cell for cell in samples + free if any(bad(group, cell, server) > LIMITED_SAMPLES for server in pair)}

    def check(name, cells, metric, high=None, low=None, is_gain=False):
        """A limit of 0 means clearly lower. A gain also has to hold for the mean over those cells that count on their own."""
        if not cells:
            return
        judge(name, f"all {len(cells)}", cells, metric, low, high)
        if is_gain:
            own = [cell for cell in cells if cell in counted]
            if own:
                judge(name, f"{len(own)} that count", own, metric, low, high)
            else:
                result.append((OPEN, f"{name}: no cell counts on its own"))

    def judge(name, which, cells, metric, low, high):
        values = [value for runner in group if (value := mean(cells, *pair, metric)(runner)) is not None]
        found, same = interval(values), [over(group, copies(cells, (server,), metric)) for server in pair]
        outcome, note = decide(found, same, low, high, metric), ""
        if outcome == HOLDS and high == 0 and agreeing(values, -1) < AGREEING_RUNNERS:
            outcome, note = OPEN, f"   {100 * agreeing(values, -1):.0f}% of the runners agree"
        if outcome == HOLDS and (bad_cells := [title(cell) for cell in cells if cell in broken]):
            outcome, note = OPEN, f"   too many samples failed or missed the rate: {', '.join(bad_cells)}"
        bounds = "below 0" if high == 0 else " to ".join(f"{bound:+g}%" for bound in (low, high) if bound is not None)
        result.append((outcome, f"{name}, {which}: {show(found)}, limit {bounds}   copies {', '.join(map(show, same))}{note}"))

    def each(name, limits_of_cells, metric, sign=1):
        """The limit of its row for every single cell. sign: -1 if less is worse."""
        outcomes = collections.defaultdict(list)
        for cell, bound in limits_of_cells.items():
            found = over(group, lambda runner: runner.change(cell, (candidate, None), ("release", None), metric))
            outcome = decide_cell(found, [over(group, copies([cell], (server,), metric)) for server in pair], metric=metric, **{"high" if sign > 0 else "low": bound})
            note = ""
            if outcome == HOLDS and cell in broken:
                outcome, note = OPEN, ", too many samples failed or missed the rate"
            if outcome != HOLDS:
                outcomes[outcome].append(f"{title(cell)} {show(found)}, limit {bound:+g}%{note}")
        if limits_of_cells:
            result.append((FAILS if outcomes[FAILS] else OPEN if outcomes[OPEN] else HOLDS, f"{name}, each of {len(limits_of_cells)} cells on its own: " + ("; ".join(outcomes[FAILS] + outcomes[OPEN]) or "none is clearly worse than its limit")))

    def select(*groups, share=None, side=None):
        return [cell for cell in samples if cell[1] in groups and share in (None, cell[3]) and side in (None, cell[6])]

    speed = {name: [cell for cell in free if cell[6] is None and (cell[4] == "new-tcp") == (name == "one request per connection")] for name in ("up to 64 requests per connection", "one request per connection")}
    if part == "four":
        check("P99", samples, P99, 10)
        check("CPU time", samples, CPU, 2)
        everything = [cell for cells in speed.values() for cell in cells]
        check("requests/s without a rate", everything, "rps", low=-3)
        each("P99", dict.fromkeys(samples, 10), P99)
        each("CPU time", dict.fromkeys(samples, 2), CPU)
        each("requests/s without a rate", dict.fromkeys(everything, -3), "rps", -1)
    else:
        ordinary = select(*ORDINARY)
        check("P99, ordinary", ordinary, P99, 0, is_gain=True)
        check("CPU time, ordinary", ordinary, CPU, 0, is_gain=True)
        for name, metric in (("P99.9", P999), ("P99 end to end", SEEN_P99)):
            check(f"{name}, ordinary", ordinary, metric, 5)
        for name, chosen in [(f"{share}% load", select(*ORDINARY, share=share)) for share in (50, 65, 80)] + [(kind, select(kind)) for kind in ORDINARY]:
            check(f"P99, {name}", chosen, P99, 5)
            check(f"P50 end to end, {name}", chosen, SEEN_P50, 5)
            check(f"CPU time, {name}", chosen, CPU, 3)
        high = select("reused", "sleeping", share=80) if part == "two" else []  # Here both steps need about 2% more CPU time, so its limit is wider. It hides behind the new connections above.
        for name, metric in (("P99", P99), ("P50 end to end", SEEN_P50), ("CPU time", CPU)):
            check(f"{name}, 80% load on reused connections", high, metric, 5)
        for name, metric, bound in (("P99, ordinary", P99, 5), ("P50 end to end, ordinary", SEEN_P50, 5), ("CPU time, ordinary", CPU, 3)):
            each(name, {cell: 5 if cell in high else bound for cell in ordinary}, metric)
        for name, cells in speed.items():
            check(f"requests/s without a rate, {name}", cells, "rps", low=-3)
            check(f"CPU time without a rate, {name}", cells, CPU, LIMITS["free CPU"][name])
        each("requests/s without a rate", {cell: -3 for cells in speed.values() for cell in cells}, "rps", -1)
        each("CPU time without a rate", {cell: LIMITS["free CPU"][name] for name, cells in speed.items() for cell in cells}, CPU)
        for side in dict.fromkeys(cell[6] for cell in select("slow")):
            check(f"P99, slow {side}", select("slow", side=side), P99, LIMITS["slow P99"])
            check(f"CPU time, slow {side}", select("slow", side=side), CPU, LIMITS["slow CPU"])
            if side in KNOWN_LOSS:
                change, models = mean(select("slow", side=side), *pair, P999), collections.defaultdict(list)
                for runner in group:
                    if (value := change(runner)) is not None:
                        models[runner.model].append(value)
                by_model = ", ".join(f"{model} x{len(values)} {100 * math.expm1(statistics.fmean(values)):+.0f}" for model, values in models.items())
                result.append((KNOWN, f"P99.9, slow {side}: {show(over(group, change))}   copies {', '.join(show(over(group, copies(select('slow', side=side), (server,), P999))) for server in pair)}   {by_model}"))
        check("P99.9, slow work on other paths", [cell for cell in select("slow") if cell[6] not in KNOWN_LOSS], P999, LIMITS["slow P99.9"])
        check("P99, busy", select("busy"), P99, LIMITS["busy P99"])
        check("CPU time, busy", select("busy"), CPU, LIMITS["busy CPU"][kernel])
        each("P99, busy", dict.fromkeys(select("busy"), LIMITS["busy P99"]), P99)
        each("CPU time, busy", dict.fromkeys(select("busy"), LIMITS["busy CPU"][kernel]), CPU)
    found, same = over(group, highest((candidate, None), ("release", None), MEMORY)), [over(group, highest((server, True), (server, False), MEMORY)) for server in pair]
    outcome = decide(found, same, high=2, metric=MEMORY)
    served = samples + [cell for cell in free if cell[6] is None]  # Next to a busy program only the release and Axum run without a rate.
    lost = any(bad(group, cell, server, False) > LIMITED_SAMPLES for cell in served for server in pair)
    if (part, kernel) != ("one", "6.8"):  # Only the busy program runs there, and next to it a server on one CPU rarely reaches its highest peak.
        result.append((OPEN if outcome == HOLDS and lost else outcome, f"memory, highest peak of each runner: {show(found)}, limit +2%   copies {', '.join(map(show, same))}"))
    # A failed sample can mean a server that crashes, hangs or sends a wrong response. This is no matter of 5%.
    failed = {server: [row for runner in group for row in runner.rows if row["server"] == server and row["status"] != "passed"] for server in pair}
    counts = ", ".join(f"{NAMES[server]} {len(rows)}" for server, rows in failed.items())
    result.append((OPEN if len(failed[candidate]) > len(failed["release"]) else HOLDS, f"failed samples, not more than of the release: {counts}" + "".join(f"\n           {server}, {title(key(row))}: {row['reason']}" for server, rows in failed.items() for row in rows[:10])))
    return result


def plan():
    """The cells, repetitions and servers that repeat827.py measures. It stays the only place that names them."""
    names = dict(RATE_REQUESTS=131072, RATE_BATCH=64, MAX_REQUESTS_PER_CLIENT=4096, await_port=None, cpu_snapshot=None, request_phase=None)
    found = types.ModuleType("plan")
    found.__file__ = "/one/two/three/repeat827.py"  # It looks for the benchmarks two folders above itself.
    before = {name: sys.modules.get(name) for name in ("apart", "run")}
    sys.modules.update({name: types.SimpleNamespace(**names) for name in before})
    try:
        exec(compile(Path(__file__).with_name("repeat827.py").read_text(), "repeat827.py", "exec"), found.__dict__)
    finally:
        sys.modules.update({name: value for name, value in before.items() if value})
    return found


RUNNERS = {("one", "7.0"): 12, ("two", "7.0"): 16, ("four", "7.0"): 8, ("one", "6.8"): 8, ("two", "6.8"): 8}
PROGRAMS = Path(__file__).with_name("programs827.json")  # The SHA-256 of each program in the plan. The one of the client is that for the current system.


def expected(planned, part, kernel):
    """How often each row has to be in a complete log."""
    chosen, rows = [cell for cell in planned.cells(part) if kernel == "7.0" or cell.group == "busy"], collections.Counter()
    kinds = dict.fromkeys((cell.clients, cell.mode, cell.polls, cell.side if cell.side == "neighbor" else None) for cell in chosen)
    wanted = [("sample", cell, planned.repetitions(part, cell)) for cell in chosen] + [("capacity", planned.Cell("capacity", kind[0], None, *kind[1:]), planned.CALIBRATIONS) for kind in kinds]
    for kind, cell, count in wanted:
        for arm in planned.servers(part, cell):
            for repetition in range(1, count + 1):
                for side in (cell.side, f"{cell.side}-later") if cell.side == planned.LONG else (cell.side,):
                    rows[(kind, *cell._replace(side=side), arm.removesuffix("-copy"), arm.endswith("-copy"), repetition)] += 1
    return rows


def gaps(part, kernel, group, planned, programs):
    """What the logs of a part lack. Without this, a limit could hold because the cell that breaks it is missing."""
    found, numbers, wanted = [], collections.Counter(runner.number for runner in group), expected(planned, part, kernel)
    every = range(1, RUNNERS.get((part, kernel), 0) + 1)
    found += [f"runner {number} is missing" for number in every if not numbers[number]] + [f"runner {number} is there {count} times" for number, count in numbers.items() if count > 1]
    found += [f"runner {number} is not in the plan" for number in numbers if number not in every]
    for runner in group:
        rows = collections.Counter((*key(row), row["server"], row["copy"], row["repetition"]) for row in runner.rows)
        for text, rest in (("misses", wanted - rows), ("has more than", rows - wanted)):
            if rest:
                found.append(f"{runner.name} {text} {sum(rest.values())} planned samples, for example {title(next(iter(rest))[:7])} {' '.join(map(str, next(iter(rest))[7:]))}")
        other = [name for name, sha in runner.programs.items() if sha != programs.get(name.removesuffix("-copy")) and not (name == "client" and kernel == "6.8")]
        if other or not runner.programs:
            found.append(f"{runner.name} has other programs than the plan: {', '.join(sorted({name.removesuffix('-copy') for name in other})) or 'it names none'}")
    return found


# A server that loses a known time, next to the same one without this loss. Its name, the percentile, and the limits of benchmarks/apart.py in µs.
LOSSES = (("all", P50, (9.0, 13.0), "10 µs on each request"), ("tail", P99, (195.0, 240.0), "200 µs on every 50th request"))


def known_losses(runners):
    """Whether the comparison shows a known loss. Without this it can not be trusted."""
    result = []
    for name, metric, bounds, text in LOSSES:
        shown = []
        for runner in runners:
            sides = {cell[6]: cell for cell in runner.table if cell[1] == "control"}
            levels = [runner.level(sides[side], "release", which) if side in sides else None for side, which in ((name, metric), ("none", P50))]
            if None not in levels:
                shown.append(levels[0] - levels[1])
        middle = statistics.median(shown) if shown else None
        result.append((middle is not None and bounds[0] <= middle <= bounds[1], f"{text}: " + ("missing" if middle is None else f"{middle:.1f} µs above the median without a loss, limits {bounds[0]:.0f} to {bounds[1]:.0f} µs")))
    return result


# One in 10,000 requests sleeps for 1 ms, on a new server and on one that keeps running. The trials have shown this loss, and the plan names it.
KNOWN_LOSS = ("own-1", "own-1-later")
# The limits for what gets worse or has more noise. They leave room above the trials.
LIMITS = {"free CPU": {"up to 64 requests per connection": 3, "one request per connection": 15}, "slow P99": 15, "slow P99.9": 20, "slow CPU": 5, "busy P99": 10, "busy CPU": {"7.0": 10, "6.8": 35}}


WORSE = {}  # How many single cells and metrics are clearly worse in each part.


def report(part, kernel, group):
    rows = [row for runner in group for row in runner.rows]
    servers = [name for name in NAMES if any(row["server"] == name for row in rows)]
    models = collections.Counter(runner.model for runner in group)
    print(f"\n# {CPUS[part]}, Linux {kernel}: {len(group)} runners, {', '.join(f'{count} {model}' for model, count in models.most_common())}")
    print("systems " + ", ".join(f"{name} x{count}" for name, count in collections.Counter(runner.release for runner in group).items()))
    print(f"samples {len(rows)}, failed {sum(row['status'] != 'passed' for row in rows)}, unfinished {[runner.name for runner in group if not runner.end]}")
    hashes = collections.Counter(json.dumps(runner.binaries, sort_keys=True) for runner in group)
    print(f"sets of binaries: {len(hashes)}")
    samples = list(dict.fromkeys(key(row) for row in rows if row["kind"] == "sample" and row["group"] != "control"))
    free = list(dict.fromkeys(key(row) for row in rows if row["kind"] == "capacity"))
    present = {cell: [name for name in servers if any(row["server"] == name for row in rows if key(row) == cell)] for cell in samples + free}

    def line(name, get):
        return name.ljust(34) + "".join(show(over(group, lambda runner: get(runner, metric))).ljust(25) for metric, _ in COLUMNS)

    for one, other in (("both", "release"), ("both", "axum"), ("release", "axum"), ("first", "release"), ("first", "axum")):
        if not {one, other} <= set(servers):
            continue
        shared = [cell for cell in samples if {one, other} <= set(present[cell])]
        open_cells = {cell: reasons for cell in shared if (reasons := valid(group, cell, (one, other)))}
        print(f"\n## {NAMES[one]} against {NAMES[other]}, %")
        print("cell".ljust(34) + "".join(name.ljust(25) for _, name in COLUMNS) + "P99, us")
        for cell in shared:
            levels = " / ".join(f"{statistics.median(found):,.0f}" if (found := [v for runner in group if (v := runner.level(cell, name, P99)) is not None]) else "n/a" for name in (one, other))
            print(line(title(cell), lambda runner, metric: runner.change(cell, (one, None), (other, None), metric)) + levels + ("  OPEN: " + ", ".join(open_cells[cell]) if cell in open_cells else ""))
        parts = [(kind, [cell for cell in shared if cell[1] == kind]) for kind in dict.fromkeys(cell[1] for cell in shared)]
        parts += [(f"ordinary {share}%", [cell for cell in shared if cell[1] in ORDINARY and cell[3] == share]) for share in (50, 65, 80)] + [("ordinary", [cell for cell in shared if cell[1] in ORDINARY])]
        for name, chosen in parts:
            counted = [cell for cell in chosen if cell not in open_cells]
            for text, cells in ((f"{name}, all {len(chosen)}", chosen), (f"{name}, {len(counted)} that count", counted)):
                if cells:
                    print(line(text, lambda runner, metric: mean(cells, one, other, metric)(runner)))
        speed = [cell for cell in free if cell[6] is None and {one, other} <= set(present[cell])]
        print("without a rate: requests/s".ljust(34) + show(over(group, mean(speed, one, other, "rps"))) + "   CPU " + show(over(group, mean(speed, one, other, CPU))) + "   memory " + show(over(group, highest((one, None), (other, None), MEMORY))))
        # Every single cell and metric that is clearly worse, also without a rate. Without any difference it would be one in 40.
        pairs = [(cell, metric, name, 1) for cell in shared for metric, name in COLUMNS[:-1]] + [(cell, metric, name, sign) for cell in speed for metric, name, sign in (("rps", "requests/s", -1), (CPU, "CPU", 1), (CLIENT, "CPU of the client", 1))]
        pairs = [pair for pair in pairs if pair[1] != CLIENT or not pair[0][5]]  # A client that never sleeps always needs all of its CPU time.
        worse = [f"{'without a rate ' if cell[0] == 'capacity' else ''}{title(cell)}: {name} {show(found)}" for cell, metric, name, sign in pairs
                 if (found := over(group, lambda runner: runner.change(cell, (one, None), (other, None), metric))) and (found[1] > 0 if sign > 0 else found[2] < 0)]
        print(f"clearly worse in {len(worse)} of {len(pairs)} comparisons of single cells" + "".join(f"\n    {text}" for text in worse))
        if (one, other) == ("both", "release"):
            WORSE[part, kernel] = len(worse), len(pairs)
        if other == "release":
            for model in models:
                some = [runner for runner in group if runner.model == model]
                print(f"  {model}, {len(some)}: " + "; ".join(f"{name} " + " / ".join(f"{100 * math.expm1(statistics.fmean(found)):+.0f}" if (found := [v for runner in some if (v := mean(cells, one, other, metric)(runner)) is not None]) else "n/a" for metric in (SEEN_P50, P99, CPU))
                                                                   for name, cells in parts if cells) + "  (P50 end to end / P99 / CPU, %)")

    print("\ncopies, P99 over all cells: " + ", ".join(f"{NAMES[name]} {show(over(group, copies(samples, (name,))))}" for name in servers))
    if part == "two" and {"release", "axum"} <= set(servers):
        print("\n## The observation of #800: P99 of the first request on a connection, 64 clients")
        for cell in samples:
            if cell[1] in ("reused", "sleeping") and cell[2] == 64:
                print(title(cell).ljust(34) + "".join(f"{NAMES[one]} against {NAMES[other]} {show(over(group, lambda runner: runner.change(cell, (one, None), (other, None), 'first_p99_us')))}".ljust(62)
                                                      for one, other in (("release", "axum"), ("both", "release"), ("both", "axum"))))
    return {(part, kernel, candidate): limits(part, kernel, candidate, group, samples, free) for candidate in ("both",) if candidate in servers}  # The first step alone has no limits.


def main(paths):
    runners, verdicts = [Runner(path) for path in paths], {}
    # The part of a job that ends early does not count. The job runs again.
    for runner in runners:
        if runner.rows and not runner.end:
            print(f"LEFT OUT, because the job did not end: {runner.name}")
    for runner in runners:
        if not runner.rows:
            print(f"LEFT OUT, because it has no results: {runner.name}")
    runners = [runner for runner in runners if runner.end and runner.rows]
    planned, programs, lacks = plan(), json.loads(PROGRAMS.read_text()) if PROGRAMS.exists() else {}, {}
    for part in CPUS:
        for kernel in sorted({runner.kernel for runner in runners}, reverse=True):
            group = [runner for runner in runners if (runner.part, runner.kernel) == (part, kernel)]
            if group:
                verdicts.update(report(part, kernel, group))
                lacks[part, kernel] = gaps(part, kernel, group, planned, programs)
    for part, kernel in RUNNERS:
        if (part, kernel) not in lacks:
            print(f"\nNOT COMPLETE: {CPUS[part].lower()}, Linux {kernel}: no runner")
            verdicts[part, kernel, "both"], lacks[part, kernel] = [(OPEN, "every limit of this part")], ["no runner"]
    losses = known_losses(runners)
    print("\n# A known loss is visible")
    for is_visible, text in losses:
        print(f"{'yes' if is_visible else 'NO '}  {text}")
    for (part, kernel, candidate), found in verdicts.items():
        print(f"\n# Limits: {NAMES[candidate]} against the release, {CPUS[part].lower()}, Linux {kernel}")
        if lacks[part, kernel]:
            print(f"The logs are not complete, so every limit stays open: {len(lacks[part, kernel])} gaps" + "".join(f"\n    {text}" for text in lacks[part, kernel][:12]))
            found[:] = [(outcome, text) if outcome in (KNOWN, OPEN) else (OPEN, f"{text}   ({outcome.strip()} without these gaps)") for outcome, text in found]
        if len({runner.model for runner in runners if (runner.part, runner.kernel) == (part, kernel) and runner.rows}) < 2:
            print("Only one CPU model, so every limit stays open.")
            found[:] = [(outcome, text) if outcome in (KNOWN, OPEN) else (OPEN, f"{text}   ({outcome.strip()} on one model)") for outcome, text in found]
        if not all(is_visible for is_visible, _ in losses):
            print("The comparison does not show a known loss, so every limit stays open.")
            found[:] = [(outcome, text) if outcome in (KNOWN, OPEN) else (OPEN, f"{text}   ({outcome.strip()} without this)") for outcome, text in found]
        for outcome, text in found:
            print(f"{outcome}  {text}")
    found = [outcome for rows in verdicts.values() for outcome, _ in rows]
    if found:
        print(f"\n{len(found) - found.count(KNOWN)} limits: {found.count(HOLDS)} hold, {found.count(FAILS)} fail, {found.count(OPEN)} stay open")
        print("Single cells and metrics that are clearly worse, one in 40 by chance: " + "; ".join(f"{CPUS[part].lower()}, Linux {kernel} {count} of {total}" for (part, kernel), (count, total) in WORSE.items()))


if __name__ == "__main__":
    main(sys.argv[1:])

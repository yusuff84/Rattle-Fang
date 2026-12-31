#!/usr/bin/env python3
"""Offline report of the instructions and calls that one more request adds to each compiled function."""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import hashlib
import importlib.util
from itertools import accumulate
import json
from pathlib import Path
import re
import statistics
from typing import NamedTuple

# Isolated Python mode does not put the script directory on sys.path.
_LAYOUT_SPEC = importlib.util.spec_from_file_location("elf_layout", Path(__file__).resolve().with_name("elf_layout.py"))
if _LAYOUT_SPEC is None or _LAYOUT_SPEC.loader is None:
    raise RuntimeError("ELF layout reader unavailable")
elf = importlib.util.module_from_spec(_LAYOUT_SPEC)
_LAYOUT_SPEC.loader.exec_module(elf)

SCHEMA = 1
COLLECTION = "collection.json"
MAX_COLLECTION_BYTES = 64 * 1024
MAX_PROFILE_BYTES = 128 * 1024 * 1024
MAX_FUNCTIONS = 20_000
MAX_CALL_PAIRS = 200_000
MAX_NAME = 240
MAX_REPORT_BYTES = 16 * 1024 * 1024
MAX_COUNT = (1 << 64) - 1
LINE_BITS = 6
ROWS = 30

# Executed operations follow from the program. The simulation adds results of a modeled cache and branch predictor.
COUNTED = {"Ir": "instructions", "Dr": "data reads", "Dw": "data writes",
           "Bc": "conditional branches", "Bi": "indirect branches"}
MODELED = {"I1mr": "L1 instruction misses", "D1mr": "L1 data read misses", "D1mw": "L1 data write misses",
           "ILmr": "last-level instruction misses", "DLmr": "last-level data read misses",
           "DLmw": "last-level data write misses", "Bcm": "conditional mispredictions",
           "Bim": "indirect mispredictions"}
EVENTS = (*COUNTED, *MODELED)
OBJECTS = ("server", "loader")
UNRESOLVED = "[unresolved]"
UNAVAILABLE = {"elapsed_time": "emulation does not measure time", "resident_pages": "not observed",
               "execution_samples": "not observed", "inlined_functions": "counted for the function that contains them"}

NAME = re.compile(r"\((\d+)\)(?: (.+))?")
POSITION = re.compile(r"0x[0-9a-f]+|[+-]?\d+|\*")
SAFE_NAME = re.compile(r"[A-Za-z0-9_.$:+~<>\[\] ?@(),*&=#'!;{}-]{1,%d}" % MAX_NAME)
CACHE = re.compile(r"(I1|D1|LL) cache:\s+([0-9A-Za-z ,-]{1,80})")
DIGEST = re.compile(r"[0-9a-f]{64}")
HEADER_KEYS = ("version", "creator", "pid", "cmd", "part", "desc", "positions", "events", "summary", "totals")


class Function(NamedTuple):
    object: str
    name: str


class Profile(NamedTuple):
    events: tuple
    totals: tuple
    cache: dict
    costs: dict      # function -> list of counts, in the order of `events`
    addresses: dict  # function -> executed instructions per address
    calls: Counter   # (caller, callee) -> calls


def count(text):
    if not text.isascii() or not text.isdecimal() or int(text) > MAX_COUNT:
        raise ValueError("invalid count")
    return int(text)


def costs(cells, width):
    """One count for each event. Callgrind leaves out zeros at the end of a row."""
    if len(cells) > width:
        raise ValueError("too many cells in a cost line")
    return [*map(count, cells), *[0] * (width - len(cells))]


def safe_name(name):
    """Keep a compiled name. Never keep a raw address or text that is not an ordinary symbol, such as a path."""
    # Callgrind gives each level of a recursive function its own suffix.
    name = re.sub(r"'\d+$", "", name)
    if name == "???" or re.fullmatch(r"0x[0-9a-fA-F]+", name):
        return UNRESOLVED
    if SAFE_NAME.fullmatch(name):
        return name
    return f"[redacted-{hashlib.sha256(name.encode()).hexdigest()[:12]}]"


def object_role(path):
    """The collector stores the images under these names. Another path is not exported."""
    name = path.rsplit("/", 1)[-1]
    return name if name in OBJECTS else "other"


class Names:
    """One table of compressed names: `(1) text` defines an entry and `(1)` refers to it."""

    def __init__(self, convert=lambda text: text):
        self.convert = convert
        self.raw, self.known = {}, {}

    def read(self, field):
        match = NAME.fullmatch(field)
        if match is None:
            raise ValueError("unsupported name in profile")
        key, text = match.groups()
        if text is None:
            if key not in self.known:
                raise ValueError("reference to an undefined name")
        elif self.raw.setdefault(key, text) != text:
            raise ValueError("name defined twice")
        elif key not in self.known:
            self.known[key] = self.convert(text)
        return self.known[key]


def header_fields(lines):
    """Read `key: value` lines up to the first line of another kind. Return them and the index of that line."""
    fields, cache = {}, {}
    for index, line in enumerate(lines):
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition(": ")
        if not separator or key not in HEADER_KEYS:
            break
        if key == "desc":
            if match := CACHE.fullmatch(value.strip()):
                cache[match[1]] = match[2]
        elif key in fields:
            raise ValueError("repeated header field")
        else:
            fields[key] = value.split()
    else:
        raise ValueError("profile without cost lines")
    return fields, cache, index


def parse_profile(text):
    """Read the original cost and call records of one complete profile.

    Every row counts, whichever of its cells are zero. The rows must add up to the total that Callgrind wrote, for
    every event, so a skipped, repeated or truncated row is an error."""
    lines = text.splitlines()
    if not lines or lines[0] != "# callgrind format":
        raise ValueError("not a Callgrind profile")
    fields, cache, first = header_fields(lines)
    if fields.get("version") != ["1"] or fields.get("positions") not in (["instr"], ["instr", "line"]):
        raise ValueError("unsupported profile version or positions")
    if fields.get("part", ["1"]) != ["1"]:
        raise ValueError("profile is one part of several")
    events = tuple(fields.get("events", ()))
    if not events or events[0] != "Ir" or len(set(events)) != len(events) or not set(events) <= set(EVENTS):
        raise ValueError("unsupported profile events")
    width, positions = len(events), len(fields["positions"])

    objects, functions, files = Names(object_role), Names(safe_name), Names()
    result, addresses, calls = {}, {}, Counter()
    current_object = function = callee_object = callee = totals = None
    address, pending = 0, None
    for line in lines[first:]:
        if not line:
            continue
        if totals is not None:
            raise ValueError("data after the profile totals")
        if line[0] in "0123456789+-*":
            cells = line.split()
            if function is None or not all(POSITION.fullmatch(cell) for cell in cells[:positions]) or len(cells) < positions:
                raise ValueError("invalid cost line")
            position = cells[0]
            address = address if position == "*" else int(position, 0) + (address if position[0] in "+-" else 0)
            if not 0 <= address <= MAX_COUNT:
                raise ValueError("instruction address outside the supported range")
            row = costs(cells[positions:], width)
            if pending is None:
                total = result[function]
                for index, value in enumerate(row):
                    total[index] += value
                if row[0]:
                    addresses[function][address] += row[0]
            else:
                # The line after `calls=` has the inclusive cost of the callee, which its own rows already have.
                calls[pending] += called
                pending = None
            continue
        if pending is not None:
            raise ValueError("call without a cost line")
        key, separator, value = line.partition("=")
        if separator and key == "ob":
            current_object, function = objects.read(value), None
        elif separator and key == "cob":
            callee_object = objects.read(value)
        elif separator and key in ("fl", "fi", "fe", "cfi", "cfl"):
            files.read(value)
        elif separator and key == "fn":
            if current_object is None:
                raise ValueError("function without an object")
            function = Function(current_object, functions.read(value))
            result.setdefault(function, [0] * width)
            addresses.setdefault(function, Counter())
        elif separator and key == "cfn":
            callee = Function(callee_object or current_object, functions.read(value))
        elif separator and key == "calls":
            if function is None or callee is None or len(value.split()) != 1 + positions:
                raise ValueError("invalid call")
            called, pending = count(value.split()[0]), (function, callee)
            # Keep a callee even if it has no cost row, so its calls are not lost.
            result.setdefault(callee, [0] * width)
            addresses.setdefault(callee, Counter())
            callee_object = callee = None
        elif line.startswith("totals: "):
            totals = costs(line.split()[1:], width)
        else:
            raise ValueError("unsupported profile line")
        if len(result) > MAX_FUNCTIONS or len(calls) > MAX_CALL_PAIRS:
            raise ValueError("profile exceeds collection bound")
    if totals is None or pending is not None:
        raise ValueError("profile is not complete")
    # `summary` in the header is not compared: Callgrind 3.22 counts a few instructions there that no row has.
    if [sum(row[index] for row in result.values()) for index in range(width)] != totals or not totals[0]:
        raise ValueError("function costs do not add up to the profile totals")
    return Profile(events, tuple(totals), cache, result, addresses, calls)


def check_collected(log, profile):
    """Require the counters that Valgrind printed at exit, which it does not derive from the profile, to match."""
    lines = re.findall(r"^==\d+== Collected : ([\d ]+)$", log, re.M)
    if len(lines) != 1 or tuple(costs(lines[0].split(), len(profile.events))) != profile.totals:
        raise ValueError("Valgrind log and profile have different totals")


def read_bounded(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("input exceeds collection bound")
    return data


def profile_name(requests, repetition):
    return f"{requests}-{repetition}.callgrind"


def log_name(profile):
    return profile.removesuffix(".callgrind") + ".log"


def load_collection(directory):
    """Read the receipt of the collector and require every file that it names."""
    collection = json.loads(read_bounded(directory / COLLECTION, MAX_COLLECTION_BYTES))
    if not isinstance(collection, dict) or type(collection.get("schema_version")) is not int \
            or collection["schema_version"] != SCHEMA:
        raise ValueError("unsupported collection version")
    if collection.get("status") == "unavailable" and isinstance(collection.get("reason"), str):
        return collection
    numbers = [collection.get(key) for key in ("low", "high", "repetitions", "requests_per_connection")]
    if collection.get("status") != "complete" or any(type(number) is not int or number < 1 for number in numbers):
        raise ValueError("malformed collection receipt")
    low, high, repetitions, _ = numbers
    profiles = [profile_name(requests, repetition) for requests in (low, high) for repetition in range(repetitions)]
    names = {*OBJECTS, "request", *profiles, *map(log_name, profiles)}
    files = collection.get("sha256")
    if low >= high or not isinstance(files, dict) or set(files) != names \
            or not all(isinstance(digest, str) and DIGEST.fullmatch(digest) for digest in files.values()):
        raise ValueError("malformed collection receipt")
    if not isinstance(collection.get("options"), list) or not isinstance(collection.get("response"), dict) \
            or not all(isinstance(collection.get(key), str) for key in ("valgrind", "workload")):
        raise ValueError("malformed collection receipt")
    return collection


def read_verified(directory, collection, name):
    data = read_bounded(directory / name, MAX_PROFILE_BYTES)
    if hashlib.sha256(data).hexdigest() != collection["sha256"][name]:
        raise ValueError("collected file differs from its receipt")
    return data


class Layout(NamedTuple):
    origin: int
    segments: list  # executable file ranges
    groups: list    # (start, end) of each symbol range group, sorted by start
    reach: list     # largest end of the groups up to each index


def image_layout(data):
    """The code ranges of the server image from the layout reader, or None if the reader does not support the image."""
    try:
        header = elf.ELF_HEADER.unpack_from(data)
        origin, _ = elf.load_inventory(data, header[5], header[10], header[9])
        layout = elf.inspect(data)
    except (ValueError, elf.struct.error):
        return None
    segments = [(row["image_relative_start"], row["image_relative_start"] + row["file_bytes"])
                for row in layout["load_segments"] if row["permissions"][2] == "x"]
    groups = [(row["image_relative_start"], row["image_relative_start"] + row["size_bytes"])
              for row in layout["symbol_range_groups"]]
    return Layout(origin, segments, groups, list(accumulate((end for _, end in groups), max)))


def symbol_groups(layout, addresses):
    """Map executed server addresses to the group ordinals of the layout report, and count those without a group.

    Every address must be in an executable segment of the image, otherwise the profiles belong to another file."""
    found, unassigned = set(), 0
    for address in addresses:
        relative = address - layout.origin
        if not any(start <= relative < end for start, end in layout.segments):
            raise ValueError("executed address outside the server image")
        # Ranges can overlap, so look back until no earlier one reaches the address.
        index = bisect_right(layout.groups, (relative, elf.U64_MAX)) - 1
        hits = []
        while index >= 0 and layout.reach[index] > relative:
            if relative < layout.groups[index][1]:
                hits.append(index)
            index -= 1
        found.update(hits)
        unassigned += not hits
    return sorted(found), unassigned


def often(growth, requests):
    """Whether something happens in at least every second additional request."""
    return 2 * growth >= requests


def repetition_growth(low, high, requests):
    """Signed growth from the low to the high profile, for everything that either of them observed."""
    calls = {pair: high.calls[pair] - low.calls[pair] for pair in {*low.calls, *high.calls}}
    entered, recursive, regular = Counter(), Counter(), set()
    for (caller, callee), growth in calls.items():
        # Separate unresolved functions share one label, so a call between them is not known to be recursion.
        if caller == callee and callee.name != UNRESOLVED:
            recursive[callee] += growth
            continue
        entered[callee] += growth
        if often(growth, requests):
            regular |= {caller, callee}
    regular |= {function for function, growth in entered.items() if often(growth, requests)}
    zeros = [0] * len(high.events)
    functions = {}
    for function in {*low.costs, *high.costs}:
        before, after = low.addresses.get(function, Counter()), high.addresses.get(function, Counter())
        functions[function] = {
            "costs": [b - a for a, b in zip(low.costs.get(function, zeros), high.costs.get(function, zeros), strict=True)],
            "calls": entered[function], "recursive_calls": recursive[function], "regular": function in regular,
            "lines": {address >> LINE_BITS for address in after if often(after[address] - before[address], requests)},
        }
    return functions


def unavailable_report(reason):
    return {"schema_version": SCHEMA, "scope": "offline_callgrind_requests", "status": "unavailable",
            "reason": reason, "totals": None, "functions": None}


def build(directory):
    """Compute the report from the original files of one collection."""
    collection = load_collection(directory)
    if collection["status"] == "unavailable":
        return unavailable_report(collection["reason"])
    image = read_verified(directory, collection, "server")
    for name in ("loader", "request"):
        read_verified(directory, collection, name)
    low, high = collection["low"], collection["high"]
    requests = high - low
    repetitions, observed = [], defaultdict(set)
    events = cache = None
    totals, profiles = [], {}
    for repetition in range(collection["repetitions"]):
        pair = []
        for total_requests in (low, high):
            name = profile_name(total_requests, repetition)
            profile = parse_profile(read_verified(directory, collection, name).decode("utf-8", errors="replace"))
            check_collected(read_verified(directory, collection, log_name(name)).decode("utf-8", errors="replace"), profile)
            if events is None:
                events, cache = profile.events, profile.cache
            if (profile.events, profile.cache) != (events, cache):
                raise ValueError("profiles were collected with different settings")
            for function, addresses in profile.addresses.items():
                observed[function] |= addresses.keys()
            profiles[name] = dict(zip(events, profile.totals))
            pair.append(profile)
        repetitions.append(repetition_growth(*pair, requests))
        totals.append([b - a for a, b in zip(pair[0].totals, pair[1].totals, strict=True)])

    layout = image_layout(image)
    empty = {"costs": [0] * len(events), "calls": 0, "recursive_calls": 0, "regular": False, "lines": set()}
    rows, unassigned = [], 0
    regular_costs, other_costs = [0] * len(repetitions), [0] * len(repetitions)
    regular_lines = [set() for _ in repetitions]
    for function in sorted(observed):
        kept = [one.get(function, empty) for one in repetitions]
        # Work that is not regular in every repetition depends on something else, such as time.
        regular = all(one["regular"] for one in kept)
        for index, one in enumerate(kept):
            (regular_costs if regular else other_costs)[index] += one["costs"][0]
            if regular:
                regular_lines[index] |= {(function.object, line) for line in one["lines"]}
        groups = None
        if layout is not None and function.object == "server":
            groups, outside = symbol_groups(layout, observed[function])
            unassigned += outside
        rows.append({
            "name": function.name, "object": function.object, "per_request": regular,
            "growth": {event: [one["costs"][index] for one in kept] for index, event in enumerate(events)},
            "calls": [one["calls"] for one in kept], "recursive_calls": [one["recursive_calls"] for one in kept],
            "code_lines": [len(one["lines"]) for one in kept],
            "observed_code_lines": len({address >> LINE_BITS for address in observed[function]}),
            "symbol_range_groups": groups,
        })
    rows.sort(key=lambda row: (-statistics.median_low(row["growth"]["Ir"]), row["object"], row["name"]))
    return {
        "schema_version": SCHEMA, "scope": "offline_callgrind_requests", "status": "complete", "reason": None,
        "workload": {key: collection[key] for key in ("workload", "low", "high", "repetitions", "requests_per_connection",
                                                      "response")},
        "additional_requests": requests,
        "tool": {"valgrind": collection["valgrind"], "options": collection["options"], "simulated_cache": cache or None},
        "events": {"counted": [event for event in events if event in COUNTED],
                   "modeled": [event for event in events if event in MODELED]},
        "sha256": collection["sha256"], "profile_totals": profiles,
        "totals": {
            "growth": {event: [one[index] for one in totals] for index, event in enumerate(events)},
            "per_request_function_instructions": regular_costs, "other_function_instructions": other_costs,
            "per_request_function_code_lines": [len(lines) for lines in regular_lines],
        },
        "functions": rows,
        "layout": {"status": "unavailable", "reason": "image outside the supported ELF subset"} if layout is None else
                  {"status": "measured", "server_addresses_without_symbol_range": unassigned},
        "unavailable": {**UNAVAILABLE, **{event: "not collected" for event in EVENTS if event not in events}},
    }


def plain(name):
    """Without the instance hash of a generic function, which changes with unrelated code."""
    return re.sub(r"#[0-9a-f]+", "", name)


def spread(values):
    return {"median": statistics.median_low(values), "minimum": min(values), "maximum": max(values)}


def difference(baseline, candidate):
    """The change of the medians. Ranges that do not overlap show more than the variation between repetitions."""
    before, after = spread(baseline), spread(candidate)
    return {"baseline": before, "candidate": after, "change": after["median"] - before["median"],
            "ranges_overlap": before["minimum"] <= after["maximum"] and after["minimum"] <= before["maximum"]}


def by_plain_name(report):
    """Add up the instances of one generic function."""
    groups = {}
    for row in report["functions"]:
        groups.setdefault((row["object"], plain(row["name"])), []).append(row)
    return groups


def compare(baseline, candidate):
    """Compare two reports that were computed from their original profiles, before any rounding."""
    for report in (baseline, candidate):
        if report["status"] != "complete":
            return {**unavailable_report(report["reason"]), "scope": "offline_callgrind_comparison"}
    same = ("additional_requests", "tool", "events")
    settings = ("low", "high", "repetitions", "requests_per_connection")
    if any(baseline[key] != candidate[key] for key in same) \
            or any(baseline["workload"][key] != candidate["workload"][key] for key in settings) \
            or any(baseline["sha256"][key] != candidate["sha256"][key] for key in ("loader", "request")):
        raise ValueError("collections are not comparable")
    events = [*baseline["events"]["counted"], *baseline["events"]["modeled"]]
    left, right = by_plain_name(baseline), by_plain_name(candidate)
    absent = [0] * baseline["workload"]["repetitions"]

    def total(rows, value):
        return [sum(column) for column in zip(*(value(row) for row in rows), strict=True)] if rows else absent

    rows = []
    for key in sorted({*left, *right}):
        sides = left.get(key, []), right.get(key, [])
        rows.append({
            "object": key[0], "name": key[1], "observed": {"baseline": bool(sides[0]), "candidate": bool(sides[1])},
            "growth": {event: difference(*(total(side, lambda row: row["growth"][event]) for side in sides))
                       for event in events},
            **{field: difference(*(total(side, lambda row: row[field]) for side in sides))
               for field in ("calls", "recursive_calls", "code_lines")},
        })
    rows.sort(key=lambda row: (-abs(row["growth"]["Ir"]["change"]), row["object"], row["name"]))
    return {
        "schema_version": SCHEMA, "scope": "offline_callgrind_comparison", "status": "complete", "reason": None,
        "workload": baseline["workload"], "additional_requests": baseline["additional_requests"],
        "tool": baseline["tool"], "events": baseline["events"],
        "sha256": {"baseline": baseline["sha256"], "candidate": candidate["sha256"]},
        "same_server_image": baseline["sha256"]["server"] == candidate["sha256"]["server"],
        "same_response": baseline["workload"]["response"] == candidate["workload"]["response"],
        "totals": {**{event: difference(baseline["totals"]["growth"][event], candidate["totals"]["growth"][event])
                      for event in events},
                   **{name: difference(baseline["totals"][name], candidate["totals"][name])
                      for name in ("per_request_function_instructions", "other_function_instructions",
                                   "per_request_function_code_lines")}},
        "functions": rows, "unavailable": baseline["unavailable"],
    }


TOTAL_TITLES = {"per_request_function_instructions": "instructions, functions that run for each request",
                "other_function_instructions": "instructions, all other functions",
                "per_request_function_code_lines": "distinct 64-byte code lines"}
LIMITS = ("Inlined code counts for the function that contains it. Counts are not time, and equal counts do not mean "
          "equal CPU time. Modeled events come from a simulated cache and branch predictor, not from this machine.")


def rate(value, divisor, sign=""):
    # Adding zero turns a negative value that rounds to zero into a plain zero.
    return f"{round(value / divisor, 2) + 0.0:{sign},.2f}"


def heading(report, title):
    lines = [f"# {title}", ""]
    if report["status"] != "complete":
        return [*lines, f"Unavailable: {report['reason']}. This is not a count of zero.", ""], False
    workload, cache = report["workload"], report["tool"]["simulated_cache"]
    lines += [f"Workload `{workload['workload']}`: {workload['low']:,} and {workload['high']:,} requests, "
              f"{workload['repetitions']} repetitions, {report['tool']['valgrind']}.",
              "Simulated cache: " + ("; ".join(f"{name} {shape}" for name, shape in cache.items()) if cache else "unavailable")
              + ".", ""]
    return lines, True


def event_title(event):
    return COUNTED.get(event) or f"{MODELED[event]} (model)"


def summary(report):
    lines, complete = heading(report, "Executed work per request")
    if not complete:
        return "\n".join(lines)
    requests = report["additional_requests"]

    def cells(values, divisor):
        return " | ".join(rate(value, divisor) for value in spread(values).values())

    lines += [f"Server SHA-256 {report['sha256']['server']}", "",
              "| Per request | Median | Minimum | Maximum |", "| --- | ---: | ---: | ---: |"]
    lines += [f"| {event_title(event)} | {cells(values, requests)} |" for event, values in report["totals"]["growth"].items()]
    lines += [f"| {title} | {cells(report['totals'][name], 1 if name.endswith('lines') else requests)} |"
              for name, title in TOTAL_TITLES.items()]
    lines += ["", f"Largest functions of {len(report['functions']):,}. The JSON report has all of them.", "",
              "| Function | Image | For each request | Instructions | Calls | Code lines |",
              "| --- | --- | --- | ---: | ---: | ---: |"]
    for row in report["functions"][:ROWS]:
        lines.append(f"| `{row['name']}` | {row['object']} | {'yes' if row['per_request'] else 'no'} | "
                     f"{rate(statistics.median_low(row['growth']['Ir']), requests)} | "
                     f"{rate(statistics.median_low(row['calls']), requests)} | {statistics.median_low(row['code_lines'])} |")
    return "\n".join([*lines, "", LIMITS, ""])


def comparison_summary(report):
    lines, complete = heading(report, "Change of executed work per request")
    if not complete:
        return "\n".join(lines)
    requests = report["additional_requests"]

    def cells(one, divisor=requests):
        return (f"{rate(one['baseline']['median'], divisor)} | {rate(one['candidate']['median'], divisor)} | "
                f"{rate(one['change'], divisor, '+')} | {'yes' if one['ranges_overlap'] else 'no'}")

    if report["same_server_image"]:
        lines += ["Both sides are the same server image, so every change is variation of the measurement.", ""]
    if not report["same_response"]:
        lines += ["The two servers sent different responses.", ""]
    lines += ["| Per request | Baseline | Candidate | Change | Ranges overlap |", "| --- | ---: | ---: | ---: | --- |"]
    lines += [f"| {TOTAL_TITLES.get(name) or event_title(name)} | {cells(one, 1 if name.endswith('lines') else requests)} |"
              for name, one in report["totals"].items()]
    changed = [row for row in report["functions"] if row["growth"]["Ir"]["change"] or not all(row["observed"].values())]
    lines += ["", f"{len(changed):,} of {len(report['functions']):,} functions changed or were observed on one side only. "
              "The JSON report has all of them.", "",
              "| Function | Instructions, baseline | Candidate | Change | Ranges overlap |", "| --- | ---: | ---: | ---: | --- |"]
    for row in changed[:ROWS]:
        missing = [side for side, seen in row["observed"].items() if not seen]
        note = f" (not observed in the {missing[0]})" if missing else ""
        lines.append(f"| `{row['name']}`{note} | {cells(row['growth']['Ir'])} |")
    return "\n".join([*lines, "", "A function that was not observed executed nothing under this name. The compiler can have "
                      "inlined or renamed it.", LIMITS, ""])


def write_report(output, name, report, text):
    payload = (json.dumps(report, indent=1, allow_nan=False) + "\n").encode()
    if len(payload) > MAX_REPORT_BYTES:
        raise ValueError("report exceeds collection bound")
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    (output / f"{name}.json").write_bytes(payload)
    (output / f"{name}.md").write_text(text, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("report", help="report one collection")
    one.add_argument("collection", type=Path)
    two = commands.add_parser("compare", help="compare two collections of the same workload")
    two.add_argument("baseline", type=Path)
    two.add_argument("candidate", type=Path)
    for command in (one, two):
        command.add_argument("--output", required=True, type=Path, help="new report directory")
    args = parser.parse_args()
    try:
        if args.command == "report":
            report = build(args.collection)
            write_report(args.output, "callgrind-report", report, summary(report))
        else:
            report = compare(build(args.baseline), build(args.candidate))
            write_report(args.output, "callgrind-comparison", report, comparison_summary(report))
    except OSError as error:
        parser.exit(1, f"collection or output unavailable: {error.strerror}\n")
    except (ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"collection refused: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

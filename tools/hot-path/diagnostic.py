#!/usr/bin/env python3
"""Version 2 of the ordinary request path measurement: a diagnostic without a budget, from the profiles of version 1."""
import argparse
import hashlib
import json
import re
import statistics
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hot_path

VERSION = 2
# The form of the record. Records with other fields or other units are not comparable.
FORMAT = 2
REQUESTS = hot_path.HIGH - hot_path.LOW
OFTEN = hot_path.PER_REQUEST * REQUESTS
METRICS = {"code_lines": "64-byte code lines", "growth": "Instructions, ordinary functions",
           "other_growth": "Instructions, all other functions", "stack_bytes": "Stack estimate, bytes"}
# Exact counts for all `REQUESTS`. Only the report divides and rounds them.
GROWTH = ("growth", "other_growth")
PROFILES = [f"{name}-{requests}-{repetition}.callgrind" for name in hot_path.WORKLOADS
            for requests in (hot_path.LOW, hot_path.HIGH) for repetition in range(hot_path.REPETITIONS)]
INPUTS = ["server", "disassembly", *PROFILES]
# The stack estimate walks the graph once for each function, so these limits bound its work.
MAX_FUNCTIONS, MAX_CALLS = 2_000, 20_000
# None is a value without evidence in the disassembly. It is never a measured zero.
UNAVAILABLE = {"frame": None, "size": None, "unlisted": None, "call_sites": None}
# The address, the bytes if there are any, and the instruction.
INSTRUCTION = re.compile(r"^( *([0-9a-f]+):\t)(?:([0-9a-f ]+)\t)?(.*)", re.MULTILINE)
# The parser of version 1 counts a constant reservation, but only in the prologue. It cannot count a size in a register
# or a negative constant. A later `push` is no evidence, because data between functions can look like one.
CONSTANT = re.compile(r"(?:subq?\s+\$0x[0-9a-f]+|leaq?\s+-0x[0-9a-f]+\(%rsp\)),\s*%rsp\b")
UNCOUNTED = re.compile(r"(?:subq?\s+%\w+|(?:add|sub)q?\s+\$0xf{8}[0-9a-f]{8}),\s*%rsp\b")


def parse_code(text):
    """Frame, size, unlisted bytes and call sites per function, from `objdump -d --insn-width=15`.

    The size ends after the last listed instruction, so it includes listed padding or data before the next function.
    `unlisted` is the part of the size without a listed instruction. Without the bytes of the last instruction, both are
    unavailable. A frame is unavailable if no instruction is listed, if a reservation cannot be counted, or if the
    prologue reserves nothing and a later instruction does."""
    frames, _, sites = hot_path.parse_code(INSTRUCTION.sub(r"\1\4", text))
    sizes, listed, uncounted, late = {}, {}, set(), set()
    current, start, prologue = None, 0, 0
    for line in text.splitlines():
        if header := re.match(r"([0-9a-f]+) <(.+)>:$", line):
            start, current, prologue = int(header.group(1), 16), header.group(2), hot_path.PROLOGUE
            listed[current] = 0
            sizes.pop(current, None)
            uncounted.discard(current)
            late.discard(current)
        elif current is not None and (code := INSTRUCTION.match(line)):
            length = len((code.group(3) or "").split())
            listed[current] += length
            sizes[current] = int(code.group(2), 16) + length - start if length else None
            if code.group(4).startswith("call"):
                prologue = 0
            if UNCOUNTED.match(code.group(4)):
                uncounted.add(current)
            elif prologue <= 0 and CONSTANT.match(code.group(4)):
                late.add(current)
            prologue -= 1
    if not any(listed.values()):
        raise ValueError("no instruction bytes in the disassembly")
    uncounted.update(function for function in late if frames[function] == hot_path.RETURN_ADDRESS)
    return {function: {"frame": frame if function in sizes and function not in uncounted else None,
                       "size": (size := sizes.get(function)), "unlisted": None if size is None else size - listed[function],
                       "call_sites": sites.get(function, 0)} for function, frame in frames.items()}


def growth(low, high):
    """The signed difference for every key of either profile."""
    return {key: high.get(key, 0) - low.get(key, 0) for key in {*low, *high}}


def select(calls):
    """The ordinary functions, and the calls between them that support the stack estimate.

    A call is frequent if it grows by at least `OFTEN`. A function is ordinary if it is on either side of a frequent
    call, or if the signed growth of the calls from all other functions adds up to `OFTEN`. The supporting calls are the
    frequent ones. A function that no other function calls frequently is supported by every call that grows and comes
    from an ordinary function."""
    frequent = {call for call, count in calls.items() if count >= OFTEN}
    totals = {}
    for (caller, callee), count in calls.items():
        if caller != callee:
            totals[callee] = totals.get(callee, 0) + count
    shared = ({callee for callee, total in totals.items() if total >= OFTEN}
              - {callee for caller, callee in frequent if caller != callee})
    functions = {function for call in frequent for function in call} | shared
    return functions, frequent | {(caller, callee) for (caller, callee), count in calls.items()
                                  if count > 0 and callee in shared and caller in functions}


def reachable(start, callees):
    """`start` and every function that it calls, directly or not."""
    found, pending = {start}, [start]
    while pending:
        new = callees[pending.pop()] - found
        found |= new
        pending.extend(new)
    return found


def deepest(functions, calls, frames):
    """The largest sum of frames along the supporting calls, and its groups of functions.

    Functions that can call each other form one group, and a group counts the frame of each member once. Such a sum is a
    conservative estimate and not the length of a simple path: it is never less than a path that enters each function
    once, but there can be no path with that sum."""
    if len(functions) > MAX_FUNCTIONS or len(calls) > MAX_CALLS:
        raise ValueError(f"the graph has more than {MAX_FUNCTIONS} functions or {MAX_CALLS} calls")
    callees = {function: set() for function in functions}
    for caller, callee in calls:
        callees[caller].add(callee)
    reach = {function: reachable(function, callees) for function in functions}
    known = {}
    # A function reaches more than any callee outside its group, so each callee is known before its callers.
    for function in sorted(functions, key=lambda one: (len(reach[one]), one)):
        if function in known:
            continue
        group = sorted(other for other in reach[function] if function in reach[other])
        outside = set().union(*(callees[member] for member in group)).difference(group)
        size, path = max((known[callee] for callee in outside), default=(0, []))
        known.update(dict.fromkeys(group, (size + sum(frames[member] for member in group), [group, *path])))
    return max(known.values())


def detail(low, high):
    """What the additional requests of one repetition add: everything that its metrics are computed from."""
    functions, calls = select(growth(low[1], high[1]))
    if not functions:
        raise ValueError("no function runs for every request")
    kept, other = {function: {"lines": set(), "growth": 0} for function in functions}, 0
    for (function, address), count in growth(low[0], high[0]).items():
        if function not in functions:
            other += count
            continue
        kept[function]["growth"] += count
        if count >= OFTEN:
            kept[function]["lines"].add(address >> hot_path.LINE_BITS)
    return {"functions": kept, "other_growth": other, "calls": calls}


def summarize(one, code):
    """A repetition with its details in a fixed order and the metrics that follow from them."""
    functions = {function: {"lines": sorted(set(kept["lines"])), "growth": kept["growth"]}
                 for function, kept in one["functions"].items()}
    calls = sorted({(caller, callee) for caller, callee in one["calls"]})
    # A call always pushes the return address, even if the rest of the frame is unavailable.
    frames = {function: code[function]["frame"] or hot_path.RETURN_ADDRESS for function in functions}
    stack, path = deepest(set(functions), calls, frames)
    return {
        "functions": functions, "calls": calls, "path": path,
        "code_lines": len({line for kept in functions.values() for line in kept["lines"]}),
        "growth": sum(kept["growth"] for kept in functions.values()),
        "other_growth": one["other_growth"],
        "stack_bytes": stack,
    }


def choose(repetitions):
    """The index of the repetition with the median of each metric. The first one wins a tie.

    All values are exact integers, and all repetitions have the same divisor, so no rounding can cause a tie."""
    values = {metric: [one[metric] for one in repetitions] for metric in METRICS}
    return {metric: found.index(statistics.median_low(found)) for metric, found in values.items()}


def build(details, code, inputs):
    """The complete record. Everything except the details, the code of the functions and the inputs is computed here."""
    used = {function for repetitions in details.values() for one in repetitions for function in one["functions"]}
    code = {function: code.get(function, UNAVAILABLE) for function in used}
    workloads = {}
    for name, repetitions in details.items():
        repetitions = [summarize(one, code) for one in repetitions]
        workloads[name] = {"repetitions": repetitions, "chosen": choose(repetitions)}
    return {"version": VERSION, "format": FORMAT, "requests": REQUESTS, "inputs": inputs, "workloads": workloads,
            "functions": code}


def measure(server, profiles):
    """Read the profiles that `hot_path.py measure` wrote for the same server."""
    inputs = {}

    def text(name, data):
        """The text of an input. Its identity comes from the same bytes that are parsed."""
        inputs[name] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        return data.decode(errors="replace")

    def counts(name, requests, repetition):
        profile = f"{name}-{requests}-{repetition}.callgrind"
        return hot_path.parse_counts(text(profile, (profiles / profile).read_bytes()))

    with server.open("rb") as file:
        inputs["server"] = {"sha256": hashlib.file_digest(file, "sha256").hexdigest(), "bytes": file.tell()}
    # An instruction has at most 15 bytes, so each one stays on its own line.
    code = parse_code(text("disassembly", subprocess.check_output(["objdump", "-d", "--insn-width=15", str(server)])))
    details = {name: [detail(counts(name, hot_path.LOW, repetition), counts(name, hot_path.HIGH, repetition))
                      for repetition in range(hot_path.REPETITIONS)] for name in hot_path.WORKLOADS}
    return build(details, code, inputs)


def canonical(record):
    return json.dumps(record, sort_keys=True)


def whole(numbers, low=float("-inf")):
    return all(type(number) is int and number >= low for number in numbers)


def identified(inputs):
    """Whether there is one size and SHA-256 digest for each input, and nothing else."""
    return set(inputs) == set(INPUTS) and all(
        set(one) == {"sha256", "bytes"} and whole([one["bytes"]], 1) and re.fullmatch("[0-9a-f]{64}", one["sha256"])
        for one in inputs.values())


def evident(code):
    """Whether the values of a function are possible measurements, or None where there can be no evidence."""
    frame, size, unlisted, sites = (code[field] for field in UNAVAILABLE)
    if len(code) != len(UNAVAILABLE) or sites is None:
        return code == UNAVAILABLE
    return (whole([sites], 0) and (frame is None or whole([frame], hot_path.RETURN_ADDRESS))
            and (unlisted is None if size is None else whole([size], 1) and whole([unlisted], 0) and unlisted < size))


def consistent(record):
    """Whether each value has a valid form and the record is exactly what its own details give."""
    details = {name: workload["repetitions"] for name, workload in record["workloads"].items()}
    repetitions = [one for found in details.values() for one in found]
    kept = [function for one in repetitions for function in one["functions"].values()]
    return (set(details) == set(hot_path.WORKLOADS)
            and all(len(found) == hot_path.REPETITIONS for found in details.values())
            and whole(one["other_growth"] for one in repetitions)
            and all(whole([function["growth"]]) and whole(function["lines"], 0) for function in kept)
            and all(evident(code) for code in record["functions"].values())
            and identified(record["inputs"])
            and canonical(build(details, record["functions"], record["inputs"])) == canonical(record))


def load(path):
    """Read a record. Another version or format, a missing part or a value that does not follow from the details is
    refused."""
    record = json.loads(path.read_text())
    for field, supported in (("version", VERSION), ("format", FORMAT)):
        value = record.get(field) if isinstance(record, dict) else None
        if type(value) is not int or value != supported:
            raise ValueError(f"{path.name} has {field} {value!r}, and only {field} {supported} is supported")
    try:
        valid = consistent(record)
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError(f"{path.name} does not have the form of version {VERSION}, format {FORMAT}") from error
    if not valid:
        raise ValueError(f"{path.name} is not consistent")
    return record


def chosen(record, name, metric):
    """The repetition that gives this metric."""
    workload = record["workloads"][name]
    return workload["repetitions"][workload["chosen"][metric]]


def by_name(record, name):
    """Per plain function name: code lines, code bytes, frame and call sites. Instances of one generic function add up,
    and a sum with an unavailable part is unavailable."""
    instances = {}
    for function, kept in chosen(record, name, "code_lines")["functions"].items():
        code = record["functions"][function]
        instances.setdefault(hot_path.plain(function), []).append(
            (len(kept["lines"]), code["size"], code["frame"], code["call_sites"]))
    return {function: [None if None in column else combine(column) for combine, column in zip((sum, sum, max, sum), zip(*rows))]
            for function, rows in instances.items()}


def cell(value):
    return "unavailable" if value is None else value if isinstance(value, str) else f"{value:,}"


def table(after, before):
    """The functions that changed, or the largest ones if there is no earlier record."""
    old = after if before is None else before
    # A function that is not on the path uses no code lines there. Its other values are not zero.
    absent = [0, "–", "–", "–"]
    rows = [function for function in {*old, *after} if before is None or old.get(function) != after.get(function)]
    rows.sort(key=lambda function: (-abs(after.get(function, absent)[0] - (before or {}).get(function, absent)[0]), function))
    lines = ["| Function | Code lines used | Code bytes | Frame bytes | Call sites |", "| --- | ---: | ---: | ---: | ---: |"]
    for function in rows[:hot_path.ROWS]:
        note = " (new on this path)" if function not in old else " (gone from this path)" if function not in after else ""
        cells = [f"{cell(a)} → {cell(b)}" if a != b else cell(b)
                 for a, b in zip(old.get(function, absent), after.get(function, absent))]
        lines.append(f"| `{function}`{note} | " + " | ".join(cells) + " |")
    return lines if rows else [*lines, "| None | | | | |"]


def shown(record, name, metric):
    """The value of a metric in the report. Instructions are rounded here and nowhere else."""
    one = chosen(record, name, metric)
    if metric in GROWTH:
        return cell(round(one[metric] / REQUESTS))
    missing = metric == "stack_bytes" and any(record["functions"][function]["frame"] is None for function in one["functions"])
    return cell(one[metric]) + (" (incomplete)" if missing else "")


def evidence(record, name):
    """What the disassembly does not show about the ordinary functions of any repetition."""
    code = record["functions"]
    used = sorted({function for one in record["workloads"][name]["repetitions"] for function in one["functions"]})
    lines = [f"Evidence from the disassembly, {name}:", ""]
    for title, found in (("Code bytes unavailable", [function for function in used if code[function]["size"] is None]),
                         ("Frame unavailable", [function for function in used if code[function]["frame"] is None]),
                         ("Code with unlisted bytes", [function for function in used if code[function]["unlisted"]])):
        names = ", ".join(f"`{hot_path.plain(function)}`" for function in found[:hot_path.ROWS])
        lines.append(f"- {title}: {len(found)} of {len(used)} functions" + (f": {names}" if found else ""))
    return lines


def stack(record, name):
    groups = []
    for group in chosen(record, name, "stack_bytes")["path"]:
        members = " + ".join(f"`{hot_path.plain(member)}` {cell(record['functions'][member]['frame'])}" for member in group)
        groups.append(members if len(group) == 1 else f"({members}: conservative estimate, not a simple path)")
    return f"Stack estimate, {name}: " + " → ".join(groups)


def report(record, previous=None, revision=None):
    lines = ["## Ordinary request path: version 2 diagnostic", "",
             "This diagnostic has no budget and does not decide the check. Do not compare its values with version 1.", "",
             "Code lines and the stack estimate are diagnostic proxies from an emulation and the disassembly. They are not "
             "physical measurements of cache misses or resident memory. A value that is `unavailable` has no evidence and is "
             "not zero.", "",
             "| Workload | Metric | " + ("`master` | " if previous else "") + "This revision |",
             "| --- | --- | " + ("---: | " if previous else "") + "---: |"]
    for name in hot_path.WORKLOADS:
        for metric, title in METRICS.items():
            before = f"{shown(previous, name, metric)} | " if previous else ""
            lines.append(f"| {name} | {title} | {before}{shown(record, name, metric)} |")
    if not previous:
        lines += ["", "No comparison with an earlier version 2 record is available."]
    for name in hot_path.WORKLOADS:
        title = f"What changed since `{revision}` on `master`" if previous else "Largest functions"
        lines += ["", f"### {title}, {name}", "", *table(by_name(record, name), by_name(previous, name) if previous else None),
                  "", stack(record, name), "", *evidence(record, name)]
    if previous:
        lines += ["", "A function that is gone from this path can be inlined, renamed or no longer called. "
                  "Only the disassembly of the build shows which."]
    lines += ["", "<details><summary>Inputs of this record</summary>", "", "| Input | Bytes | SHA-256 |", "| --- | ---: | --- |",
              *(f"| {name} | {record['inputs'][name]['bytes']:,} | `{record['inputs'][name]['sha256']}` |" for name in INPUTS),
              "", "</details>"]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    measuring = commands.add_parser("measure")
    measuring.add_argument("server", type=Path)
    measuring.add_argument("profiles", type=Path)
    reporting = commands.add_parser("report")
    reporting.add_argument("record", type=Path)
    reporting.add_argument("--previous", type=Path)
    reporting.add_argument("--revision")
    options = parser.parse_args()
    if options.command == "measure":
        record = measure(options.server.resolve(), options.profiles)
        (options.profiles / "diagnostic.json").write_text(canonical(record) + "\n")
        return
    record, previous = load(options.record), None
    if options.previous:
        try:
            previous = load(options.previous)
        except (OSError, ValueError) as error:
            print(f"The earlier record is not comparable: {error}.\n")
    print(report(record, previous, options.revision))


if __name__ == "__main__":
    main()

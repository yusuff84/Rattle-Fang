"""Negative controls on real profiles. This file is only for a run in the fork."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import diagnostic
import hot_path
import master_diagnostic

server, source = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
failures = []


def check(name, passed, note=""):
    print(f"{'PASS' if passed else 'FAIL'} {name} {note}", flush=True)
    if not passed:
        failures.append(name)


def outcome(tool, profiles):
    try:
        return tool.measure(server, profiles)
    except ValueError as error:
        return f"refused: {error}"


def values(record):
    if isinstance(record, str):
        return record
    return {name: {metric: (lambda one: one and one[metric])(diagnostic.chosen(record, name, metric))
                   for metric in diagnostic.METRICS} for name in hot_path.WORKLOADS}


def changed(name, key, change):
    """A copy of the profiles in which `change` replaces the text of one of them."""
    target = source.parent / f"control-{name}"
    target.mkdir()
    for profile in diagnostic.PROFILES:
        shutil.copy(source / profile, target / profile)
    path = target / key
    path.write_text(change(path.read_text(errors="replace")))
    return target


for key in diagnostic.PROFILES:
    text = (source / key).read_text(errors="replace")
    print(key, diagnostic.HEADER.findall(text), re.findall(r"^(?:totals|summary|part):.*$", text, re.M),
          sum(hot_path.parse_counts(text)[0].values()))

new, old = outcome(diagnostic, source), outcome(master_diagnostic, source)
print("values", json.dumps(values(new)))
check("unchanged profiles give the record of master", not isinstance(new, str) and new == old)

# Every instruction of an ordinary function that did not run, as an explicit zero.
listing = subprocess.check_output(["objdump", "-d", "-z", "--insn-width=15", str(server)], text=True, errors="replace")
starts, current = {}, None
for line in listing.splitlines():
    if header := re.fullmatch(r"([0-9a-f]+) <(.+)>:", line):
        current = header[2]
    elif current and (code := diagnostic.INSTRUCTION.fullmatch(line)):
        starts.setdefault(current, set()).add(int(code[1], 16))
observed = {}
for key in diagnostic.PROFILES:
    for function, pc in hot_path.parse_counts((source / key).read_text(errors="replace"))[0]:
        observed.setdefault(function, set()).add(pc)
zeroes = [(function, pc) for function in new["functions"] for pc in sorted(starts.get(function, set()) - observed.get(function, set()))]


def add_zeroes(text):
    at = text.index("\ntotals:")
    rows = "".join(f"\nfn=(9{index:07}) {function}\n{pc:#x} 0 0" for index, (function, pc) in enumerate(zeroes))
    return text[:at] + rows + text[at:]


first = diagnostic.PROFILES[0]
profiles = changed("zeroes", first, add_zeroes)
new_zero, old_zero = outcome(diagnostic, profiles), outcome(master_diagnostic, profiles)
same = lambda record: not isinstance(record, str) and all(record[part] == new[part] for part in ("workloads", "functions"))
check("explicit zeroes change nothing", same(new_zero), f"{len(zeroes)} zeroes")
check("master changes with the same zeroes", not same(old_zero), json.dumps(values(old_zero)))


def cut(text):
    lines = text.splitlines(keepends=True)
    return "".join(lines[:len(lines) * 9 // 10])


for name, change in (("cut", cut), ("command", lambda text: re.sub(r"(?m)^cmd: ", "cmd: other", text))):
    profiles = changed(name, first, change)
    check(f"{name}: refused", isinstance(result := outcome(diagnostic, profiles), str), result if isinstance(result, str) else "")
    check(f"{name}: master accepts it", not isinstance(result := outcome(master_diagnostic, profiles), str), json.dumps(values(result)))

# Facts for later work. They decide nothing here.
outside = {function: len(pcs) for function in new["functions"]
           if (pcs := observed.get(function, set()) - starts.get(function, set()))}
print("ordinary functions with observed addresses outside their listing:", json.dumps(outside))
steps = [change for line in listing.splitlines() if (code := diagnostic.INSTRUCTION.fullmatch(line))
         and "%rsp" in code[3] and (change := diagnostic.adjustment(code[3])) and change % 8]
print("constant stack changes that are not a multiple of 8:", len(steps))

# The next step of the workflow has to fail and show its message.
(source / first).write_text(cut((source / first).read_text(errors="replace")))
sys.exit(bool(failures))

"""Instructions of one request per function, from the Callgrind profiles of tools/hot-path. Arguments: tools directory, output directory."""
import json, statistics, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hot_path as h
out, result = Path(sys.argv[2]), {}
for name in h.WORKLOADS:
    totals, calls = [], []
    for repetition in range(h.REPETITIONS):
        low, high = (h.parse_counts((out / f"{name}-{n}-{repetition}.callgrind").read_text(errors="replace")) for n in (h.LOW, h.HIGH))
        one, two = {}, {}
        for sign, part in ((-1, low), (1, high)):
            for (function, _), count in part[0].items():
                key = h.plain(function); one[key] = one.get(key, 0) + sign * count / (h.HIGH - h.LOW)
            for (_, callee), count in part[1].items():
                key = h.plain(callee); two[key] = two.get(key, 0) + sign * count / (h.HIGH - h.LOW)
        totals.append(one); calls.append(two)
    keys = set().union(*totals)
    result[name] = {key: [round(statistics.median(t.get(key, 0) for t in totals), 1), round(statistics.median(c.get(key, 0) for c in calls), 2)] for key in keys}
    result[name] = {key: value for key, value in result[name].items() if value[0] >= 1}
print("PERFN " + json.dumps(result, separators=(",", ":")))
# Code lines and bytes of every function on the ordinary path.
final = json.loads((out / "result.json").read_text())
print("LINES " + json.dumps({name: {key: value[:3] for key, value in h.by_name(final, name).items()} for name in h.WORKLOADS}, separators=(",", ":")))

"""Balanced A/A and A/B runs of one probe. usage: compare.py native|sqlx OUT.json BASE CANDIDATE"""
import json
import statistics
import subprocess
import sys

kind, out, base, candidate = sys.argv[1:]
VARIANTS = {"A1": base, "B": candidate, "A2": base}
ORDERS = (("A1", "B", "A2"), ("B", "A2", "A1"), ("A2", "A1", "B"), ("A2", "B", "A1"), ("A1", "A2", "B"), ("B", "A1", "A2"))
ROUNDS = 12
if kind == "native":
    FIELDS = ("calls", "digests", "history", "ddl", "inserts", "commits", "digest_bytes", "elapsed", "client_cpu",
              "backend_cpu", "digest_time", "held", "locks")
    COUNTS = ("calls", "digests", "history", "ddl", "inserts", "commits", "digest_bytes", "locks")
    CASES = [(mode, str(h), str(m), "30" if mode == "plan" else "5")
             for mode in ("plan", "apply") for m in (1, 8, 64) for h in sorted({0, 1, m})]
else:
    FIELDS = ("calls", "digests", "ledgers", "digest_bytes", "elapsed", "client_cpu", "backend_cpu", "digest_time", "held", "one_source_check")
    COUNTS = ("calls", "digests", "ledgers", "digest_bytes")
    # Files, spans of each file, bytes of each file, pending files, repeats.
    SIZES = [(f, n) for f in (1, 8, 64) for n in (1, 8, 64)]
    CASES = [(f, n, size, 0, 3) for size in (4096, 65536) for f, n in SIZES]
    CASES += [(f, n, 4096, 1, 2) for f, n in SIZES]
    CASES += [(f, n, 4096, f, 1) for f in (8, 64) for n in (1, 8)]
    if kind == "single":
        CASES = [(1, 1, 4096, 0, 40), (8, 1, 4096, 0, 20), (64, 1, 4096, 0, 15), (1, 1, 65536, 0, 40),
                 (8, 1, 65536, 0, 20), (64, 1, 65536, 0, 10), (1, 1, 4096, 1, 20), (8, 1, 4096, 1, 20)]
    elif kind == "source":
        CASES = [(1, 1, 4096, 0, 40), (64, 1, 4096, 0, 15), (64, 1, 65536, 0, 20), (64, 8, 65536, 0, 15), (64, 64, 65536, 0, 10)]
TIMES = [f for f in FIELDS if f not in COUNTS]

rows = {}
for number in range(ROUNDS):
    for case in CASES:
        for name in ORDERS[number % len(ORDERS)]:
            text = subprocess.check_output([VARIANTS[name], "probe", *map(str, case)], text=True, timeout=600)
            for line in text.splitlines():
                row = dict(zip(FIELDS, map(int, line.split()), strict=True))
                rows.setdefault(tuple(case), {}).setdefault(name, []).append((number, row))
json.dump([{"case": c, "samples": v} for c, v in rows.items()], open(out, "w"))

print("Times are medians in microseconds. A/A is the difference of two base series, A/B of the candidate and both.\n")
print("| Case | Requests A / B | Digest requests A / B | Digest bytes A / B | " + " | ".join(
    f"{t} A / B, A/A, A/B" for t in TIMES) + " |")
print("| --- |" + " ---: |" * (3 + len(TIMES)))
for case, series in rows.items():
    counts = {}
    for name, samples in series.items():
        seen = {tuple(row[f] for f in COUNTS) for _, row in samples}
        assert len(seen) == 1, (case, name, seen)
        counts[name] = dict(zip(COUNTS, seen.pop()))
    assert counts["A1"] == counts["A2"]
    a, b = counts["A1"], counts["B"]
    cells = [" ".join(map(str, case[:-1])), *(f"{a[f]} / {b[f]}" for f in ("calls", "digests", "digest_bytes"))]
    for field in TIMES:
        value = {n: statistics.median(r[field] for _, r in s) for n, s in series.items()}
        both = statistics.median(r[field] for n in ("A1", "A2") for _, r in series[n])
        if not both:
            cells.append("-")
            continue
        cells.append(f"{both / 1000:.0f} / {value['B'] / 1000:.0f}, {100 * (value['A2'] / value['A1'] - 1) if value['A1'] else 0:+.1f}%, "
                     f"{100 * (value['B'] / both - 1):+.1f}%")
    print("| " + " | ".join(cells) + " |")

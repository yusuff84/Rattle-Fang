"""The machine code that every ordinary request runs. Arguments: tools directory, server, output directory, function names."""
import re, subprocess, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import hot_path as h
server, out, wanted = sys.argv[2], Path(sys.argv[3]), sys.argv[4:]
low, high = (h.parse_counts((out / f"plaintext-{n}-1.callgrind").read_text(errors="replace"))[0] for n in (h.LOW, h.HIGH))
rate = {}
for (function, address), count in high.items():
    value = (count - low.get((function, address), 0)) / (h.HIGH - h.LOW)
    if value >= h.PER_REQUEST: rate[address] = (function, value)
code, current = {}, None
for line in subprocess.check_output(["objdump", "-d", server], text=True, errors="replace").splitlines():
    header = re.match(r"([0-9a-f]+) <(.+)>:$", line)
    if header: current = header[2]; continue
    found = re.match(r"\s*([0-9a-f]+):\t((?:[0-9a-f]{2} )+)\s*(.*)", line)
    if found: code[int(found[1], 16)] = (current, len(found[2].split()), found[3])
lines = {}
for address, (function, _) in rate.items(): lines.setdefault(h.plain(function), {}).setdefault(address >> h.LINE_BITS, []).append(address)
total = set().union(*(set(v) for v in lines.values()))
print("CODELINES total", len(total), " ".join(f"{name}={len(v)}" for name, v in sorted(lines.items(), key=lambda x: -len(x[1]))[:14]))
for name in lines:
    if not any(name.endswith(w) for w in wanted): continue
    used = sum(code[a][1] for v in lines[name].values() for a in v if a in code)
    print(f"CODE {name}: {len(lines[name])} lines, {used} bytes used")
    before = None
    for line in sorted(lines[name]):
        addresses = sorted(lines[name][line]); share = sum(code[a][1] for a in addresses if a in code)
        print(f"-- line {line << h.LINE_BITS:x}: {len(addresses)} instructions, {share} bytes")
        for a in addresses:
            gap = "" if before is None or a == before else f"   (+{a - before})"
            print(f"  {a:x} {rate[a][1]:5.2f} {re.sub(r'  +', ' ', code[a][2]) if a in code else '?'}{gap}")
            before = a + code[a][1] if a in code else None

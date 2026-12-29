"""Show the lines of machine code that an ordinary request runs. Arguments: tools directory, output directory, server, parts of function names."""
import base64, collections, gzip, re, subprocess, sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import hot_path as h

out, server, wanted = Path(sys.argv[2]), sys.argv[3], sys.argv[4:]
low, high = (h.parse_counts((out / f"plaintext-{n}-0.callgrind").read_text(errors="replace")) for n in (h.LOW, h.HIGH))
rates = collections.defaultdict(dict)
for (function, address), count in high[0].items():
    rates[function][address] = (count - low[0].get((function, address), 0)) / (h.HIGH - h.LOW)
code, starts, current = collections.defaultdict(list), {}, None
for line in subprocess.check_output(["objdump", "-d", "--no-show-raw-insn", server], text=True, errors="replace").splitlines():
    header = re.match(r"([0-9a-f]+) <(.+)>:$", line)
    if header:
        current = header.group(2)
        starts.setdefault(current, int(header.group(1), 16))
        continue
    found = re.match(r"\s*([0-9a-f]+):\s+(.*)", line)
    if found and current:
        code[current].append((int(found.group(1), 16), re.sub(r"#[0-9a-f]+", "", " ".join(found.group(2).split()))))
# The loader maps the server at a page boundary. A function that runs always runs its first instruction.
bases = collections.Counter(min(found) - starts[name] for name, found in rates.items() if name in starts)
base = bases.most_common(1)[0][0]
print("base", hex(base), bases.most_common(3), file=sys.stderr)
text = []
for name in sorted(rates):
    hot = {address - base for address, rate in rates[name].items() if rate >= h.PER_REQUEST}
    if name not in starts or not hot or not any(part in name for part in wanted):
        continue
    lines = {address >> h.LINE_BITS for address in hot}
    text.append(f"== {h.plain(name)} at {starts[name]:x} bytes {code[name][-1][0] - starts[name]} lines {len(lines)} hot instructions {len(hot)}")
    last = None
    for address, instruction in code[name]:
        line = address >> h.LINE_BITS
        if line not in lines:
            continue
        if line != last:
            text.append(f"-- {line << h.LINE_BITS:x}")
            last = line
        rate = rates[name].get(address + base, 0)
        text.append(f"{'*' if rate >= h.PER_REQUEST else ' '} {address:x} {rate:.2f} {instruction}" if rate else f"  {address:x} . {instruction}")
packed = base64.b64encode(gzip.compress("\n".join(text).encode(), 9)).decode()
for at in range(0, len(packed), 4000):
    print("HOTZ " + packed[at:at + 4000])

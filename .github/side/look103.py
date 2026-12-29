"""Change how often a resting worker looks for reports while the workers call on demand. Arguments: microseconds for one CPU, and after how many
microseconds without a worker that comes back it takes over."""
import sys
from pathlib import Path

look, away = int(sys.argv[1]), int(sys.argv[2])
path = Path("src/pool/pace.rt")
text = path.read_text()
for old, new in (("const LOOK_MICROS: u64 = 1_000;", f"const LOOK_MICROS: u64 = {look};"), ("const AWAY_NANOS: u64 = 200_000;", f"const AWAY_NANOS: u64 = {away * 1000};")):
    if text.count(old) != 1:
        raise SystemExit(f"{text.count(old)} matches of {old}")
    text = text.replace(old, new)
path.write_text(text)

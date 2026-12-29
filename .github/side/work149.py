"""Set how long a worker works without a break before it lets others run. Argument: microseconds."""
import sys
from pathlib import Path

path, old = Path("src/pool/pace.rt"), "const WORK_NANOS: u64 = 200_000;"
text = path.read_text()
assert text.count(old) == 1
path.write_text(text.replace(old, f"const WORK_NANOS: u64 = {int(sys.argv[1]) * 1000};"))

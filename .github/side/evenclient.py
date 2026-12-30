"""Write the official request generator with the even rule for the first connections. Arguments: main.go, new file."""
import sys
from pathlib import Path

source, target = Path(sys.argv[1]).read_text(), Path(sys.argv[2])
old = "\treturn s.batch - worker*s.batch/s.clients\n"
if source.count(old) != 1:
    raise SystemExit(f"{source.count(old)} matches")
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text(source.replace(old, "\treturn s.batch - worker*s.batch/min(s.clients, s.batch)%s.batch\n"))

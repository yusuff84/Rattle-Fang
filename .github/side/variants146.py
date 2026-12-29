"""A worker that is one too many yields only if it has not yielded for so many microseconds. Argument: microseconds."""
import sys
from pathlib import Path

after = int(sys.argv[1])
path = Path("src/pool.rt")
text = path.read_text()


def change(old, new):
    global text
    assert text.count(old) == 1, (text.count(old), old)
    text = text.replace(old, new)


change("        // It has done nothing yet. The time before its start is no step.\n",
       "        let mut yielded = start;\n        // It has done nothing yet. The time before its start is no step.\n")
change("                if self.is_crowded(spare) {\n                    thread::yield_now();\n                    now = Instant::try_now().ok();\n                }\n",
       "                let is_due = match (yielded, now) {\n"
       "                    (Some(yielded), Some(now)) => now.duration_since(yielded) >= Duration::from_micros(%d),\n"
       "                    _ => true,\n                };\n"
       "                if is_due && self.is_crowded(spare) {\n                    thread::yield_now();\n                    now = Instant::try_now().ok();\n"
       "                    yielded = now;\n                }\n" % after)
path.write_text(text)

"""Change one rule of the calls on demand in src/pool/pace.rt. Argument: loyal, brief or alarm."""
import sys
from pathlib import Path

RULES = {
    # On one CPU a resting worker leaves the reports to the one that waits for them, even if that one is late.
    "loyal": ("        !worker.only_looks || self.active < self.cpus\n    }\n",
              "        !worker.only_looks || self.active < self.cpus && (self.cpus > 1 || is_unwatched)\n    }\n"),
    # A resting worker still takes what is ready, but then rests again instead of waiting beside the late one.
    "brief": ("        if worker.stands_in != Some(self.departures) { worker.stands_in = None; }\n",
              "        worker.stands_in = None;\n"),
    # A report that waits for a late worker is a surprise, so the workers call in advance for a while.
    "alarm": ("        let now = worker.now;\n        if worker.stands_in.is_none() { self.departures = self.departures.wrapping_add(1); }\n",
              "        let now = worker.now;\n"
              "        let is_late = worker.only_looks && watchers > 0 && worker.stands_in == Some(self.departures);\n"
              "        if is_late && self.taken != 0 { self.surprise(self.taken, now, true); }\n"
              "        if worker.stands_in.is_none() { self.departures = self.departures.wrapping_add(1); }\n"),
}
old, new = RULES[sys.argv[1]]
path = Path("src/pool/pace.rt")
text = path.read_text()
assert text.count(old) == 1, (sys.argv[1], text.count(old))
path.write_text(text.replace(old, new))

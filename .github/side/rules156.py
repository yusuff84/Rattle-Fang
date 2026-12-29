"""When does a worker let others run while the workers call in advance? Argument: rule. Every build also counts how long the workers call on demand and how often they yield.
now: the same rule in both modes. A turn begins again after a wait, and a yield comes only after a part of a time slice without a break.
mode: in advance the rule of pull request 552. A turn takes 100 microseconds of any kind, and then the worker yields if too many are busy.
since: in advance the same turn, but no yield until the same part of a time slice has passed since the last one."""
import sys
from pathlib import Path

rule = sys.argv[1]
assert rule in ("now", "mode", "since")
path = Path("src/pool/pace.rt")
text = path.read_text()


def change(old, new):
    global text
    assert text.count(old) == 1, (text.count(old), old)
    text = text.replace(old, new)


# Counters: the time that the pool has seen, the part of it on demand, surprises, and yields in advance and on demand.
change("    round: u32,\n    active: usize,\n}\n", "    round: u32,\n    active: usize,\n    counted: u64,\n    stats: [u64; 5],\n}\n\n"
       "impl Drop for Pace {\n    fn drop(&mut self) {\n"
       "        println!(\"pace {} {} {} {} {}\", self.stats[0], self.stats[1], self.stats[2], self.stats[3], self.stats[4]);\n    }\n}\n")
change("is_wanted: false, patrol: Patrol::Nobody, round: 0, active: 0,\n", "is_wanted: false, patrol: Patrol::Nobody, round: 0, active: 0, counted: 0, stats: [0; 5],\n")
change("        if now < self.next_count { return; }\n", "        if now < self.next_count { return; }\n"
       "        if self.counted != 0 {\n            let time = now.saturating_sub(self.counted);\n            self.stats[0] += time;\n"
       "            if self.is_on_demand(self.counted) { self.stats[1] += time; }\n        }\n        self.counted = now;\n")
change("            self.surprised = now;\n            return time;\n", "            self.surprised = now;\n            self.stats[2] += 1;\n            return time;\n")
change("        let is_on_demand = self.is_on_demand(now);\n        // In advance another one waits for reports, so a slow handler delays nobody.\n",
       "        let is_on_demand = self.is_on_demand(now);\n        self.stats[if worker.calls_on_demand { 4 } else { 3 }] += worker.breaks;\n        worker.breaks = 0;\n"
       "        worker.calls_on_demand = is_on_demand;\n        // In advance another one waits for reports, so a slow handler delays nobody.\n")
change("    was_long: bool,\n}\n", "    was_long: bool,\n    /// The workers called on demand when it took its last report.\n    calls_on_demand: bool,\n    breaks: u64,\n    yielded: u64,\n}\n")
change("round: None, lot: 0, is_timed: false, was_long: false,\n", "round: None, lot: 0, is_timed: false, was_long: false, calls_on_demand: false, breaks: 0, yielded: 0,\n")
change("    fn end_break(&mut self, now: Option<Instant>) { self.resumed = now.map_or(0, |now| nanos(now, self.epoch)); }\n",
       "    fn end_break(&mut self, now: Option<Instant>) {\n        self.resumed = now.map_or(0, |now| nanos(now, self.epoch));\n        self.yielded = self.resumed;\n        self.breaks += 1;\n    }\n")
if rule != "now":
    change("        let since = nanos(start, self.epoch).max(self.resumed);\n",
           "        if !self.calls_on_demand { return now.duration_since(start); }\n        let since = nanos(start, self.epoch).max(self.resumed);\n")
    change("        // Without a clock it does so after every turn.\n        now.map_or(true, |now| nanos(now, self.epoch).saturating_sub(self.resumed) >= self.work_nanos)\n",
           "        if !self.calls_on_demand { return " + ("true" if rule == "mode" else "now.map_or(true, |now| nanos(now, self.epoch).saturating_sub(self.yielded) >= self.work_nanos)") + "; }\n"
           "        // Without a clock it does so after every turn.\n        now.map_or(true, |now| nanos(now, self.epoch).saturating_sub(self.resumed) >= self.work_nanos)\n")
path.write_text(text)

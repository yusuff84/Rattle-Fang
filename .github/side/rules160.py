"""When do the workers call on demand? Argument: rule. Every build also counts how long they do so, how often that begins, and how often they yield.
now: with 20 reports in 10 ms that came during a step, as reviewed.
high: with 60 of them, so only at a higher load.
steady: with 20 of them, and until there are fewer than 5. So the mode does not change to and fro."""
import sys
from pathlib import Path

rule = sys.argv[1]
assert rule in ("now", "high", "steady")
path = Path("src/pool/pace.rt")
text = path.read_text()


def change(old, new):
    global text
    assert text.count(old) == 1, (text.count(old), old)
    text = text.replace(old, new)


# Counters: the time that the pool has seen, the part of it on demand, surprises, and yields in advance and on demand.
change("    round: u32,\n    active: usize,\n}\n", "    round: u32,\n    active: usize,\n    counted: u64,\n    stats: [u64; 6],\n}\n\n"
       "impl Drop for Pace {\n    fn drop(&mut self) {\n"
       "        println!(\"pace {} {} {} {} {} {}\", self.stats[0], self.stats[1], self.stats[2], self.stats[3], self.stats[4], self.stats[5]);\n    }\n}\n")
change("is_wanted: false, patrol: Patrol::Nobody, round: 0, active: 0,\n", "is_wanted: false, patrol: Patrol::Nobody, round: 0, active: 0, counted: 0, stats: [0; 6],\n")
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
change("        else if self.on_demand_from == u64::MAX { self.on_demand_from = now.max(self.in_advance_until); }\n",
       "        else if self.on_demand_from == u64::MAX {\n            self.on_demand_from = now.max(self.in_advance_until);\n            self.stats[5] += 1;\n        }\n")
if rule == "high":
    change("const MANY_OVERLAPS: u32 = 20;\n", "const MANY_OVERLAPS: u32 = 60;\n")
if rule == "steady":
    change("        if self.overlaps < MANY_OVERLAPS { self.on_demand_from = u64::MAX; }\n",
           "        let few = if self.on_demand_from == u64::MAX { MANY_OVERLAPS } else { MANY_OVERLAPS / 4 };\n        if self.overlaps < few { self.on_demand_from = u64::MAX; }\n")
path.write_text(text)

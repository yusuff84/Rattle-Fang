"""Set how many overlaps in ten milliseconds let the workers call on demand, and count what they do. Argument: the number.
Printed at the end: time that the pool has seen, the part of it on demand, surprises, breaks in advance and on demand, time in which the workers save breaks although they call in advance,
long breaks, windows with less than 20, 30, 40, 60, 100 and 150 overlaps and with more, reports, and the sum of all steps."""
import sys
from pathlib import Path

many = int(sys.argv[1])
path = Path("src/pool/pace.rt")
text = path.read_text()


def change(old, new):
    global text
    assert text.count(old) == 1, (text.count(old), old)
    text = text.replace(old, new)


change("const MANY_OVERLAPS: u32 = 20;\n", f"const MANY_OVERLAPS: u32 = {many};\n")
change("    round: u32,\n    active: usize,\n}\n", "    round: u32,\n    active: usize,\n    counted: u64,\n    stats: [u64; 16],\n}\n\n"
       "impl Drop for Pace {\n    fn drop(&mut self) {\n        println!(\"pace {} {} {} {} {} {} {} {} {} {} {} {} {} {} {} {}\", self.stats[0], self.stats[1], self.stats[2], self.stats[3], self.stats[4], self.stats[5], self.stats[6], self.stats[7], self.stats[8], self.stats[9], self.stats[10], self.stats[11], self.stats[12], self.stats[13], self.stats[14], self.stats[15]);\n    }\n}\n")
change("is_wanted: false, patrol: Patrol::Nobody, round: 0, active: 0,\n", "is_wanted: false, patrol: Patrol::Nobody, round: 0, active: 0, counted: 0, stats: [0; 16],\n")
change("        if now < self.next_count { return; }\n", "        if now < self.next_count { return; }\n"
       "        if self.counted != 0 {\n            let time = now.saturating_sub(self.counted);\n            self.stats[0] += time;\n"
       "            if self.is_on_demand(self.counted) { self.stats[1] += time; }\n"
       "            else if self.on_demand_from != u64::MAX || self.counted < self.saves_breaks_until { self.stats[5] += time; }\n        }\n        self.counted = now;\n"
       "        let place = if self.overlaps < 20 { 7 } else if self.overlaps < 30 { 8 } else if self.overlaps < 40 { 9 } else if self.overlaps < 60 { 10 }\n"
       "            else if self.overlaps < 100 { 11 } else if self.overlaps < 150 { 12 } else { 13 };\n        self.stats[place] += 1;\n")
change("            self.surprised = now;\n            return time;\n", "            self.surprised = now;\n            self.stats[2] += 1;\n            return time;\n")
change("        let is_on_demand = self.is_on_demand(now);\n        // With so many overlaps they also save breaks while they call in advance after a surprise.\n",
       "        let is_on_demand = self.is_on_demand(now);\n        self.stats[if worker.calls_on_demand { 4 } else { 3 }] += worker.breaks;\n        worker.breaks = 0;\n"
       "        worker.calls_on_demand = is_on_demand;\n        self.stats[14] += 1;\n        self.stats[15] += worker.done.saturating_sub(worker.began);\n"
       "        // With so many overlaps they also save breaks while they call in advance after a surprise.\n")
change("        if now >= self.saves_breaks_until {\n", "        self.stats[6] += 1;\n        if now >= self.saves_breaks_until {\n")
change("    was_long: bool,\n}\n", "    was_long: bool,\n    /// The workers called on demand when it took its last report.\n    calls_on_demand: bool,\n    breaks: u64,\n}\n")
change("round: None, lot: 0, is_timed: false, was_long: false,\n", "round: None, lot: 0, is_timed: false, was_long: false,\n            calls_on_demand: false, breaks: 0,\n")
change("        self.asked = self.resumed;\n        let is_long = start.map_or(false, |start|\n", "        self.asked = self.resumed;\n        self.breaks += 1;\n        let is_long = start.map_or(false, |start|\n")
path.write_text(text)

"""When does a worker let others run while the workers call in advance? Argument: rule. Every build also counts yields and the time in each state.
Both rules follow pull request 552 there: a turn takes 100 microseconds of any kind, and then the worker yields if too many are busy. If a yield takes at least 500 microseconds, another
program has probably had the CPU, and for a while the workers follow the rule for calls on demand: a turn begins again after a wait, and a yield comes only after a part of a time slice.
once: after one such yield for 100 milliseconds.
twice: after two of them in a row for a second."""
import sys
from pathlib import Path

rule = sys.argv[1]
assert rule in ("once", "twice")
times, careful = {"once": (1, 100_000_000), "twice": (2, 1_000_000_000)}[rule]
path = Path("src/pool/pace.rt")
text = path.read_text()


def change(old, new):
    global text
    assert text.count(old) == 1, (text.count(old), old)
    text = text.replace(old, new)


change("const WORK_NANOS: u64 = 100_000;\n", f"const WORK_NANOS: u64 = 100_000;\nconst LONG_BREAK_NANOS: u64 = 500_000;\nconst LONG_BREAKS: u32 = {times};\nconst CAREFUL_NANOS: u64 = {careful:_};\n")
# Counters: the time that the pool has seen, the part of it on demand, surprises, yields in advance and on demand, the time in the careful state, and long yields.
change("    round: u32,\n    active: usize,\n}\n", "    round: u32,\n    active: usize,\n    careful_until: u64,\n    long_breaks: u32,\n    counted: u64,\n    stats: [u64; 7],\n}\n\n"
       "impl Drop for Pace {\n    fn drop(&mut self) {\n"
       "        println!(\"pace {} {} {} {} {} {} {}\", self.stats[0], self.stats[1], self.stats[2], self.stats[3], self.stats[4], self.stats[5], self.stats[6]);\n    }\n}\n")
change("is_wanted: false, patrol: Patrol::Nobody, round: 0, active: 0,\n", "is_wanted: false, patrol: Patrol::Nobody, round: 0, active: 0, careful_until: 0, long_breaks: 0, counted: 0, stats: [0; 7],\n")
change("        if now < self.next_count { return; }\n", "        if now < self.next_count { return; }\n"
       "        if self.counted != 0 {\n            let time = now.saturating_sub(self.counted);\n            self.stats[0] += time;\n"
       "            if self.is_on_demand(self.counted) { self.stats[1] += time; }\n            if self.counted < self.careful_until { self.stats[5] += time; }\n        }\n        self.counted = now;\n")
change("            self.surprised = now;\n            return time;\n", "            self.surprised = now;\n            self.stats[2] += 1;\n            return time;\n")
change("        let is_on_demand = self.is_on_demand(now);\n        // In advance another one waits for reports, so a slow handler delays nobody.\n",
       "        let is_on_demand = self.is_on_demand(now);\n        self.stats[if worker.calls_on_demand { 4 } else { 3 }] += worker.breaks;\n        worker.breaks = 0;\n"
       "        worker.calls_on_demand = is_on_demand;\n        worker.is_careful = is_on_demand || now < self.careful_until;\n        // In advance another one waits for reports, so a slow handler delays nobody.\n")
change("    fn count(&mut self, now: u64) {\n", "    /// A worker has let others run from `start` until now.\n    pub(super) fn end_break(&mut self, start: u64, now: u64) {\n"
       "        if now.saturating_sub(start) < LONG_BREAK_NANOS {\n            self.long_breaks = 0;\n            return;\n        }\n"
       "        self.stats[6] += 1;\n        self.long_breaks = self.long_breaks.saturating_add(1);\n        if self.long_breaks >= LONG_BREAKS { self.careful_until = now.saturating_add(CAREFUL_NANOS); }\n    }\n\n"
       "    fn count(&mut self, now: u64) {\n")
change("    was_long: bool,\n}\n", "    was_long: bool,\n    /// The workers called on demand when it took its last report.\n    calls_on_demand: bool,\n    /// It lets others run only after enough work.\n    is_careful: bool,\n    breaks: u64,\n}\n")
change("round: None, lot: 0, is_timed: false, was_long: false,\n", "round: None, lot: 0, is_timed: false, was_long: false, calls_on_demand: false, is_careful: false, breaks: 0,\n")
change("    fn end_break(&mut self, now: Option<Instant>) { self.resumed = now.map_or(0, |now| nanos(now, self.epoch)); }\n",
       "    fn end_break(&mut self, now: Option<Instant>) {\n        self.resumed = now.map_or(0, |now| nanos(now, self.epoch));\n        self.breaks += 1;\n    }\n")
change("        let since = nanos(start, self.epoch).max(self.resumed);\n", "        if !self.is_careful { return now.duration_since(start); }\n        let since = nanos(start, self.epoch).max(self.resumed);\n")
change("        // Without a clock it does so after every turn.\n", "        if !self.is_careful { return true; }\n        // Without a clock it does so after every turn.\n")
path.write_text(text)

path = Path("src/pool.rt")
text = path.read_text()
change("        thread::yield_now();\n        let now = Instant::try_now().ok();\n        worker.end_break(now);\n        now\n    }\n",
       "        thread::yield_now();\n        let start = now;\n        let now = Instant::try_now().ok();\n        worker.end_break(now);\n        if let Some(start) = start {\n"
       "            if let Some(now) = now { self.note_break(pace::nanos(start, self.epoch), pace::nanos(now, self.epoch)); }\n        }\n        now\n    }\n\n"
       "    fn note_break(&self, start: u64, now: u64) {\n        let mut watch = self.watch.lock().unwrap();\n        if let Some(pace) = &mut watch.pace { pace.end_break(start, now); }\n    }\n")
path.write_text(text)

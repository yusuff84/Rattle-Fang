"""A worker that calls on demand yields only if it has worked for so long since its last break: a yield or a wait. Argument: microseconds."""
import sys
from pathlib import Path

after = int(sys.argv[1]) * 1000


def edit(path, changes):
    path = Path(path)
    text = path.read_text()
    for old, new in changes:
        assert text.count(old) == 1, (path, text.count(old), old)
        text = text.replace(old, new)
    path.write_text(text)


edit("src/pool.rt", [
    ("                if self.is_crowded(spare) {\n                    thread::yield_now();\n                    now = Instant::try_now().ok();\n                }\n",
     "                if worker.needs_break(now) && self.is_crowded(spare) {\n                    thread::yield_now();\n                    now = Instant::try_now().ok();\n"
     "                    worker.has_yielded(now);\n                }\n")])
edit("src/pool/pace.rt", [
    ("    /// The step is over.\n    fn finish(&mut self, now: Option<Instant>);\n",
     "    /// Whether the worker has worked for so long that it lets others run if they are too many.\n    fn needs_break(&self, now: Option<Instant>) -> bool;\n"
     "    /// Others may have run.\n    fn has_yielded(&mut self, now: Option<Instant>);\n    /// The step is over.\n    fn finish(&mut self, now: Option<Instant>);\n"),
    ("    fn needs_time(&self) -> bool { false }\n",
     "    fn needs_time(&self) -> bool { false }\n    fn needs_break(&self, _now: Option<Instant>) -> bool { true }\n    fn has_yielded(&mut self, _now: Option<Instant>) {}\n"),
    ("    fn needs_time(&self) -> bool { true }\n",
     "    fn needs_time(&self) -> bool { true }\n"
     "    fn needs_break(&self, now: Option<Instant>) -> bool {\n        now.map_or(true, |now| nanos(now, self.epoch).saturating_sub(self.fresh) >= %d)\n    }\n"
     "    fn has_yielded(&mut self, now: Option<Instant>) { self.fresh = now.map_or(0, |now| nanos(now, self.epoch)); }\n" % after),
    ("    fn begin(&mut self) {\n        self.began = self.now;\n",
     "    fn begin(&mut self) {\n        self.began = self.now;\n        if self.began.saturating_sub(self.done) >= SLOW_NANOS { self.fresh = self.began; }\n"),
    ("    /// When it was done with the one before, or with this one after its step.\n    done: u64,\n",
     "    /// When it was done with the one before, or with this one after its step.\n    done: u64,\n    /// When its last break was over.\n    fresh: u64,\n"),
    ("            epoch, now: 0, began: 0, done: 0, streak: 0,", "            epoch, now: 0, began: 0, done: 0, fresh: 0, streak: 0,")])

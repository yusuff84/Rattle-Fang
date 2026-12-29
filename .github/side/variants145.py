"""A worker gives way less often while another program shares its CPU. Arguments: factor, microseconds.
After each turn it yields as before. If that has taken at least `factor` times as long as the other busy workers would need for a turn like its last
one, somebody else has had the CPU, and the worker yields again only after it has worked for so many microseconds."""
import sys
from pathlib import Path

factor, after = int(sys.argv[1]), int(sys.argv[2])
path = Path("src/pool.rt")
text = path.read_text()


def change(old, new):
    global text
    assert text.count(old) == 1, (text.count(old), old)
    text = text.replace(old, new)


due = ("let is_due = if is_costly {\n"
       "    match (yielded, now) {\n"
       "        (Some(yielded), Some(now)) => now.duration_since(yielded) >= Duration::from_micros(%d),\n"
       "        _ => true,\n"
       "    }\n"
       "} else { true };\n"
       "let crowd = if is_due { self.crowd(spare) } else { 0 };\n"
       "if crowd != 0 {\n"
       "    thread::yield_now();\n"
       "    let back = Instant::try_now().ok();\n"
       "    is_costly = is_longer(start, now, back, %d * crowd as u64);\n"
       "    now = back;\n"
       "    yielded = back;\n"
       "}\n" % (after, factor))
variables = "        let mut yielded = start;\n        let mut is_costly = false;\n"


def indent(block, spaces):
    return "".join(" " * spaces + line + "\n" for line in block.splitlines())


if "fn work_as" in text:
    # Both parts of the change.
    change("        // It has done nothing yet. The time before its start is no step.\n", variables + "        // It has done nothing yet. The time before its start is no step.\n")
    change(indent("if self.is_crowded(spare) {\n    thread::yield_now();\n    now = Instant::try_now().ok();\n}\n", 16), indent(due, 16))
else:
    # Pull request 552.
    change("        while self.step(&mut input) {\n            let now = match input.seen.take() {\n", variables + "        while self.step(&mut input) {\n            let mut now = match input.seen.take() {\n")
    change(indent("start = if self.is_crowded(spare) {\n    thread::yield_now();\n    Instant::try_now().ok()\n} else { now };\n", 12), indent(due + "start = now;\n", 12))
change("    /// Whether more workers are busy than there are CPUs.\n    fn is_crowded(&self, spare: usize) -> bool {\n",
       "    #[cfg(test)]\n    fn is_crowded(&self, spare: usize) -> bool { self.crowd(spare) != 0 }\n\n"
       "    /// How many more workers are busy than there are CPUs.\n    fn crowd(&self, spare: usize) -> usize {\n")
change("        watch.watchers + watch.resting < spare\n", "        spare.saturating_sub(watch.watchers + watch.resting)\n")
helper = """/// Whether the time from `end` until `back` is at least `times` as long as that from `start` until `end`.
fn is_longer(start: Option<Instant>, end: Option<Instant>, back: Option<Instant>, times: u64) -> bool {
    match (start, end, back) {
        (Some(start), Some(end), Some(back)) =>
            whole_nanos(back.duration_since(end)) >= times.saturating_mul(whole_nanos(end.duration_since(start))),
        _ => false,
    }
}

fn whole_nanos(time: Duration) -> u64 {
    time.as_secs().wrapping_mul(1_000_000_000).wrapping_add(u64::from(time.subsec_nanos()))
}

"""
change("struct AdaptiveWorkers {\n", helper + "struct AdaptiveWorkers {\n")
path.write_text(text)

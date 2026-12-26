"""Diagnostic build: count the visits of the slot sweep and their time, and report them at the end."""
from pathlib import Path

path = Path("src/pool.rt")
text = path.read_text()


def replace(old, new):
    global text
    if text.count(old) != 1:
        raise SystemExit(f"{text.count(old)} matches: {old}")
    text = text.replace(old, new)


loop = """            for index in 0..self.slots.len() {
                let expired = self.expire(index, now);
                if let Some(lease) = expired { self.finish(lease); }
            }
"""
if "AtomicU64" not in text:
    replace("use std::sync::atomic::{AtomicBool, Ordering};", "use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};")
replace("    slots: Vec<Mutex<Slot>>,\n", "    slots: Vec<Mutex<Slot>>,\n    ticks: AtomicU64,\n    visits: AtomicU64,\n    visit_ns: AtomicU64,\n")
replace("            slots,\n", "            slots,\n            ticks: AtomicU64::new(0),\n            visits: AtomicU64::new(0),\n            visit_ns: AtomicU64::new(0),\n")
replace("        if let Some(error) = failure { return Err(error); }\n",
        "        if let Some(error) = failure { return Err(error); }\n        self.ticks.fetch_add(1, Ordering::Relaxed);\n")
replace(loop, "            let began = Instant::now();\n" + loop
        + "            self.visits.fetch_add(1, Ordering::Relaxed);\n            self.visit_ns.fetch_add(began.elapsed().as_nanos() as u64, Ordering::Relaxed);\n")
replace("    pub(super) fn close(&self) {\n", "    pub(super) fn close(&self) {\n"
        "        println!(\"SWEEP {} {} {}\", self.ticks.load(Ordering::Relaxed), self.visits.load(Ordering::Relaxed), self.visit_ns.load(Ordering::Relaxed));\n")
path.write_text(text)

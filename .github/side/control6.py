"""Break one rule of calls on demand, then check that a test rejects it."""
import sys
from pathlib import Path

PACE, POOL, SERVER, LIB = Path("src/pool/pace.rt"), Path("src/pool.rt"), Path("src/server.rt"), Path("src/lib.rt")
RULES, SLOW, AWAY = "workers_call_on_demand_only", "a_slow_handler_or_a_long_step_ends", "workers_call_in_advance_while"
HELP, CALLS, LEAVES = "a_worker_calls_for_help", "the_acceptor_calls_a_worker", "a_worker_takes_over"
STUCK, TIME = "a_worker_without_rest_and_without_a_free_cpu", "the_time_of_a_handler_counts"
FREE = "self.active.saturating_sub(self.away) < self.cpus"
# file, [(old, new)], name of a test that must fail
CONTROLS = {
    "none": None,
    "no-lease": (PACE, [("|until| now < until)", "|until| now < until || until <= now)")], RULES),
    "no-threshold": (PACE, [("self.is_busy = self.taken >= BUSY_REPORTS;", "self.is_busy = true;")], RULES),
    "one-place": (PACE, [("self.is_on_demand(now)) { 1 } else { WATCHERS }", "self.is_on_demand(now)) { 1 } else { 1 }")], RULES),
    "no-slow-handler": (PACE, [("if handler >= SLOW_MICROS {", "if handler >= SLOW_MICROS * 1_000_000 {")], SLOW),
    "every-handler": (PACE, [("if handler >= SLOW_MICROS {", "if handler >= SLOW_MICROS - 1 {")], SLOW),
    "no-long-step": (PACE, [("if step >= LONG_MICROS {", "if step >= LONG_MICROS * 1_000_000 {")], SLOW),
    "every-step": (PACE, [("if step >= LONG_MICROS {", "if step >= LONG_MICROS - 1 {")], SLOW),
    "no-cap": (PACE, [(".min(MAX_ADVANCE_MICROS)", ".min(MAX_ADVANCE_MICROS * 1_000)")], SLOW),
    "shorter-wins": (PACE, [("if self.in_advance_until.map_or(true, |last| last < until) {", "{")], SLOW),
    "no-away": (PACE, [("self.is_busy && !is_away && self.in_advance_until", "self.is_busy && self.in_advance_until")], AWAY),
    "stream-is-away": (PACE, [("is_away = is_away || time < GONE_MICROS;", "is_away = true;")], AWAY),
    "keeps-step": (PACE, [("        // It may find the next report at once.\n        self.note(worker, worker.ended);\n", "")], AWAY),
    "never-rests": (PACE, [("fn wait(&mut self, worker: &mut Worker) { self.note(worker, None); }", "fn wait(&mut self, worker: &mut Worker) { let _ = worker; }")], AWAY),
    "no-help": (PACE, [("if " + FREE + " {", "if " + FREE + " && self.cpus == 0 {")], HELP),
    "no-free-cpu": (PACE, [("if " + FREE + " {", "if " + FREE + " || self.cpus != 0 {")], HELP),
    "away-runs": (PACE, [(FREE, "self.active < self.cpus")], HELP),
    "stays-active": (PACE, [(" - usize::from(self.steps[place].is_some());", ";")], HELP),
    "ask-again": (PACE, [("            worker.busy_since = Some(now);\n", "")], HELP),
    "no-rest": (PACE, [("if has_rested { self.busy_since = now; }", "if has_rested && self.busy_since.is_none() { self.busy_since = now; }")], "a_worker_rests_when"),
    "never-stuck": (PACE, [("if busy < STUCK_MICROS { return false; }", "if busy < STUCK_MICROS * 1_000 { return false; }")], STUCK),
    "stuck-no-time": (PACE, [("        self.call_in_advance(now, busy, LONG_FACTOR);\n", "")], STUCK),
    "no-time-buffered": (LIB, [("    *handled = Some(write_start);\n", "")], TIME),
    "no-time-stream": (LIB, [("            *handled = Instant::try_now().ok();\n", "")], TIME),
    "no-time-deferred": (POOL, [("        *handled = Some(start);\n", "")], TIME),
    "no-time-socket": (POOL, [("        *handled = Instant::try_now().ok();\n", "")], TIME),
    "time-not-kept": (POOL, [("self.serve(lease, input, &mut worker.handled);", "self.serve(lease, input, &mut None);")], TIME),
    "time-after-send": (LIB, [("            if reuse { return Some(Next::Request); }\n", "            *handled = Instant::try_now().ok();\n            if reuse { return Some(Next::Request); }\n")], "the_time_of_a_handler_ends_before"),
    "no-call": (POOL, [("LOOK_MILLIS; }\n        let is_called = watch.watchers == 0 && watch.call();", "LOOK_MILLIS; }\n        let is_called = false;")], CALLS),
    "no-end": (POOL, [("            .ok_or(io::ErrorKind::InvalidInput.into()));\n        self.stop_looking();\n", "            .ok_or(io::ErrorKind::InvalidInput.into()));\n")], LEAVES),
    "no-close": (POOL, [("        *self.gate.lock().unwrap() = None;\n        self.stop_looking();\n", "        *self.gate.lock().unwrap() = None;\n")], LEAVES),
    "stop-only": (POOL, [("watch.pace = None;\n        let is_called = watch.watchers == 0 && watch.call();", "watch.pace = None;\n        let is_called = false;")], LEAVES),
    "busy-acceptor": (SERVER, [("        if is_due(looked, now, LOOK_MILLIS) {\n", "        if false && is_due(looked, now, LOOK_MILLIS) {\n")], "constant_arrivals_do_not_keep"),
    "long-stay": (SERVER, [("let millis = pool.look_after(Instant::try_now()?).min(left);", "let _ = pool.look_after(Instant::try_now()?); let millis = left;")], "the_acceptor_comes_back_early"),
}

if __name__ == "__main__":
    name, *result = sys.argv[1:]
    control = CONTROLS[name]
    if not result:
        if control:
            path, changes, _ = control
            text = path.read_text()
            for old, new in changes:
                if text.count(old) != 1:
                    raise SystemExit(f"{name}: {text.count(old)} matches of {old!r}")
                text = text.replace(old, new)
            path.write_text(text)
    else:
        status, log = int(result[0]), Path(result[1]).read_text(errors="replace")
        lines = log.splitlines()
        if control is None:
            ok = status == 0
        else:
            # The code must build and pass the prover, and the test must not pass. If a watchdog aborts the
            # process, the log does not name the test.
            passed = any(line.startswith("ok ") and control[2] in line for line in lines)
            ok = status != 0 and not passed and "goals that" not in log and "panicked" in log and not any(line.startswith("error") for line in lines)
        print(name, "status", status, "expected", control and control[2], "->", "ok" if ok else "WRONG")
        print("\n".join([line for line in lines if "panicked" in line or line.startswith(("not ok", "FAILED", "error"))][:12]))
        if not ok:
            print(log[-6000:])
        raise SystemExit(not ok)

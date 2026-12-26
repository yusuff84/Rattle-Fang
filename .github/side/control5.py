"""Break one rule of calls on demand, then check that a test rejects it."""
import sys
from pathlib import Path

PACE, POOL, SERVER = Path("src/pool/pace.rt"), Path("src/pool.rt"), Path("src/server.rt")
RULES, LONG, AWAY = "workers_call_on_demand_only", "a_long_step_ends", "the_acceptor_notices"
HELP, CALLS, LEAVES = "a_worker_calls_for_help", "the_acceptor_calls_a_worker", "a_worker_takes_over"
# file, [(old, new)], name of a test that must fail
CONTROLS = {
    "none": None,
    "no-lease": (PACE, [("(Some(until), Some(now)) => now < until,", "(Some(_), Some(_)) => true,")], RULES),
    "no-threshold": (PACE, [("self.is_busy = self.taken >= BUSY_REPORTS;", "self.is_busy = true;")], RULES),
    "one-place": (PACE, [("if self.is_on_demand(worker.ended) { 1 } else { WATCHERS }", "if self.is_on_demand(worker.ended) { 1 } else { 1 }")], RULES),
    "no-long-step": (PACE, [("if micros < LONG_STEP_MICROS && !has_waited { return; }", "if !has_waited { return; }")], LONG),
    "no-cap": (PACE, [("micros.min(MAX_STEP_MICROS) as u64", "micros as u64")], LONG),
    "shorter-wins": (PACE, [("if self.in_advance_until.map_or(true, |last| last < until) {", "{")], LONG),
    "no-away": (PACE, [("if away >= Duration::from_micros(AWAY_MICROS) { self.learn(now, away, true); }", "let _ = away;")], AWAY),
    "watched-away": (PACE, [("if let (Some(left), false) = (self.left, is_watched) {", "if let (Some(left), _) = (self.left, is_watched) {")], AWAY),
    "keep-left": (PACE, [("        self.left = None;\n        if !is_last", "        if !is_last")], AWAY),
    "no-help": (PACE, [("if self.is_behind(worker) {", "if self.is_behind(worker) && worker.began.is_none() {")], HELP),
    "no-free-cpu": (PACE, [(" && self.active.saturating_sub(self.away) < self.cpus", "")], HELP),
    "away-runs": (PACE, [("self.active.saturating_sub(self.away) < self.cpus", "self.active < self.cpus")], HELP),
    "stays-active": (PACE, [(" - usize::from(self.steps[place].is_some());", ";")], HELP),
    "ask-again": (PACE, [("            worker.busy_since = worker.began;\n", "")], HELP),
    "no-rest": (PACE, [("if has_rested { self.busy_since = now; }", "if has_rested && self.busy_since.is_none() { self.busy_since = now; }")], "a_worker_rests_when"),
    "no-waits": (PACE, [("self.has_waited = self.waits.is_some() && waits() != self.waits;", "self.has_waited = false;")], "a_step_that_waits"),
    "no-call": (POOL, [("let is_called = !is_watched && watch.call();", "let is_called = false; let _ = is_watched;")], CALLS),
    "no-end": (POOL, [("            .ok_or(io::ErrorKind::InvalidInput.into()));\n        self.stop_looking();\n", "            .ok_or(io::ErrorKind::InvalidInput.into()));\n")], LEAVES),
    "no-close": (POOL, [("        *self.gate.lock().unwrap() = None;\n        self.stop_looking();\n", "        *self.gate.lock().unwrap() = None;\n")], LEAVES),
    "stop-only": (POOL, [("let is_called = watch.watchers == 0 && watch.call();", "let is_called = false;")], LEAVES),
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

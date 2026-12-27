"""Break one rule of calls on demand, then check that a test rejects it."""
import sys
from pathlib import Path

PACE, POOL, SERVER = Path("src/pool/pace.rt"), Path("src/pool.rt"), Path("src/server.rt")
RULES, LONG, AWAY = "workers_call_on_demand_only", "a_long_step_ends", "workers_call_in_advance_while"
HELP, CALLS, LEAVES = "a_worker_calls_for_help", "the_acceptor_calls_a_worker", "a_worker_takes_over"
# file, [(old, new)], name of a test that must fail
CONTROLS = {
    "none": None,
    "no-lease": (PACE, [("(Some(until), Some(now)) => now < until,", "(Some(_), Some(_)) => true,")], RULES),
    "no-threshold": (PACE, [("self.is_busy = self.taken >= BUSY_REPORTS;", "self.is_busy = true;")], RULES),
    "one-place": (PACE, [("if self.is_on_demand(worker.ended) { 1 } else { WATCHERS }", "if self.is_on_demand(worker.ended) { 1 } else { 1 }")], RULES),
    "no-long-step": (PACE, [("if micros < LONG_MICROS { return; }", "if micros < LONG_MICROS * 1_000_000 { return; }")], LONG),
    "every-step": (PACE, [("if micros < LONG_MICROS { return; }", "if micros < LONG_MICROS - 1 { return; }")], LONG),
    "no-cap": (PACE, [("micros.min(MAX_LONG_MICROS) as u64", "micros as u64")], LONG),
    "shorter-wins": (PACE, [("if self.in_advance_until.map_or(true, |last| last < until) {", "{")], LONG),
    "no-away": (PACE, [("self.is_busy && !is_away && self.in_advance_until", "self.is_busy && self.in_advance_until")], AWAY),
    "stream-is-away": (PACE, [("is_away = is_away || time < Duration::from_millis(GONE_MILLIS);", "is_away = true;")], AWAY),
    "keeps-step": (PACE, [("        // It may find the next report at once.\n        self.note(worker, worker.ended);\n", "")], AWAY),
    "never-rests": (PACE, [("fn wait(&mut self, worker: &mut Worker) { self.note(worker, None); }", "fn wait(&mut self, worker: &mut Worker) { let _ = worker; }")], AWAY),
    "no-help": (PACE, [("if !self.is_behind(worker) { return false; }", "if !self.is_behind(worker) || worker.began.is_some() { return false; }")], HELP),
    "no-free-cpu": (PACE, [(" && self.active.saturating_sub(self.away) < self.cpus", "")], HELP),
    "away-runs": (PACE, [("self.active.saturating_sub(self.away) < self.cpus", "self.active < self.cpus")], HELP),
    "stays-active": (PACE, [(" - usize::from(self.steps[place].is_some());", ";")], HELP),
    "ask-again": (PACE, [("        worker.busy_since = worker.began;\n", "")], HELP),
    "no-rest": (PACE, [("if has_rested { self.busy_since = now; }", "if has_rested && self.busy_since.is_none() { self.busy_since = now; }")], "a_worker_rests_when"),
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

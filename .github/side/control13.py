"""Break one rule of calls on demand, then check that a test rejects it."""
import sys
from pathlib import Path

PACE, POOL, SERVER, LIB = Path("src/pool/pace.rt"), Path("src/pool.rt"), Path("src/server.rt"), Path("src/lib.rt")
RULES, SLOW, SOON = "workers_call_on_demand_only", "a_slow_handler_ends_calls", "slow_handlers_that_come_back_soon"
AWAY, HELP, BEHIND = "workers_call_in_advance_after_nobody", "a_worker_calls_for_help", "a_worker_is_behind_only"
CALLS, LEAVES = "the_acceptor_calls_a_worker", "a_worker_takes_over"
TIME, ONLY = "the_time_of_a_handler_counts", "the_time_of_a_handler_includes_neither"
FEW, WIRED = "only_several_workers_on_few_cpus", "the_workers_of_a_busy_server_call_on_demand"
NOTE = "    pool::note(handlers, dispatched, write_start);\n"
FREE = "self.workers.saturating_sub(resting) < self.cpus"
AGAIN = "let again = if lasted < self.advance { self.advance.saturating_mul(2) } else { 0 };"
# file, [(old, new)], name of a test that must fail
CONTROLS = {
    "none": None,
    "every-cpu": (PACE, [("if cpus > MAX_CPUS || workers < 2 { return None; }", "if cpus > MAX_CPUS * 1_000 || workers < 2 { return None; }")], FEW),
    "one-worker": (PACE, [("if cpus > MAX_CPUS || workers < 2 { return None; }", "if cpus > MAX_CPUS { return None; }")], FEW),
    "fewer-cpus": (PACE, [("if cpus > MAX_CPUS || workers < 2 { return None; }", "if cpus >= MAX_CPUS || workers < 2 { return None; }")], FEW),
    "no-lease": (PACE, [("if now < until => self.is_behind", "if now < until || until <= now => self.is_behind")], RULES),
    "no-threshold": (PACE, [("self.is_busy = self.taken >= BUSY_REPORTS;", "self.is_busy = self.taken >= BUSY_REPORTS || self.cpus != 0;")], RULES),
    "keeps-count": (PACE, [("            self.taken = 0;\n", "")], RULES),
    "one-place": (PACE, [("if now < until { 1 } else { WATCHERS }", "if now < until { 1 } else { 1 }")], RULES),
    "no-slow-handler": (PACE, [("if time >= SLOW_NANOS {", "if time >= SLOW_NANOS * 1_000_000 {")], SLOW),
    "every-handler": (PACE, [("if time >= SLOW_NANOS {", "if time >= SLOW_NANOS - 1_000 {")], SLOW),
    "no-cap": (PACE, [(".min(MAX_ADVANCE_NANOS)", ".min(MAX_ADVANCE_NANOS * 1_000)")], SLOW),
    "last-handler": (PACE, [("*time = time.saturating_add(nanos(end, start));", "*time = nanos(end, start);")], SLOW),
    "handler-stays": (PACE, [("        self.handlers = Some(0);\n", "")], SLOW),
    "no-doubling": (PACE, [(AGAIN, "let again = lasted * 0;")], SOON),
    "always-doubling": (PACE, [(AGAIN, "let again = self.advance.saturating_mul(2).max(lasted * 0);")], SOON),
    "no-away": (PACE, [("if away >= AWAY_NANOS {", "if away >= AWAY_NANOS * 1_000_000 {")], AWAY),
    "every-away": (PACE, [("if away >= AWAY_NANOS {", "if away >= AWAY_NANOS - 1_000 {")], AWAY),
    "away-watched": (PACE, [("if self.on_demand_until.is_some() && watchers == 0 {", "if self.on_demand_until.is_some() && watchers < usize::MAX {")], AWAY),
    "old-absence": (PACE, [("            self.allowed = Some(now);\n            self.left = Some(now);\n", "            self.allowed = Some(now);\n")], AWAY),
    "old-report": (PACE, [("        if watchers == 0 && now.is_some() { self.left = now; }\n", "")], AWAY),
    "late-report": (PACE, [("        if watchers == 0 && now.is_some() { self.left = now; }\n",
                            "        if watchers == 0 && now.map_or(false, |now| self.on_demand_until.map_or(false, |until| now < until)) { self.left = now; }\n")], AWAY),
    "no-help": (PACE, [(FREE, FREE + " && self.cpus == 0")], HELP),
    "no-free-cpu": (PACE, [(FREE, "self.workers.saturating_sub(resting) < usize::MAX")], HELP),
    "rest-is-active": (PACE, [(FREE, "self.workers.saturating_sub(resting * 0) < self.cpus")], HELP),
    "ask-again": (PACE, [(FREE + " { return true; }", FREE + " { worker.busy = busy; return true; }")], HELP),
    "no-rest": (PACE, [("saturating_add(step).saturating_add(rest) } else { 0 }", "saturating_add(step).saturating_add(rest) } else { self.busy }")], BEHIND),
    "short-rest": (PACE, [("if rest.saturating_mul(2) < step {", "if rest < step {")], BEHIND),
    "beside-another": (PACE, [("        if watchers != 0 { return false; }\n", "        if watchers != 0 { worker.busy = busy; return false; }\n")], BEHIND),
    "never-timed": (PACE, [("        self.handlers = Some(0);\n", "        self.handlers = None;\n")], TIME),
    "no-time-buffered": (LIB, [(NOTE, "")], TIME),
    "no-time-stream": (LIB, [("            pool::note(handlers, write_start, Instant::try_now().ok()?);\n", "")], TIME),
    "no-time-deferred": (POOL, [("        note(handlers, now, start);\n", "")], TIME),
    "no-time-socket": (POOL, [("            if let Ok(now) = Instant::try_now() { note(handlers, start, now); }\n", "            let _ = start;\n")], TIME),
    "time-of-request": (LIB, [(NOTE, "    pool::note(handlers, start, write_start);\n")], ONLY),
    "time-of-response": (LIB, [("            if reuse { return Some(Next::Request); }\n", "            pool::note(handlers, write_start, Instant::try_now().ok()?);\n            if reuse { return Some(Next::Request); }\n")], ONLY),
    "no-call": (POOL, [("LOOK_MILLIS; }\n        let is_called = watchers == 0 && watch.call();", "LOOK_MILLIS; }\n        let is_called = false;")], CALLS),
    "no-end": (POOL, [("            .ok_or(io::ErrorKind::InvalidInput.into()));\n        self.stop_looking();\n", "            .ok_or(io::ErrorKind::InvalidInput.into()));\n")], LEAVES),
    "no-close": (POOL, [("        *self.gate.lock().unwrap() = None;\n        self.stop_looking();\n", "        *self.gate.lock().unwrap() = None;\n")], LEAVES),
    "stop-only": (POOL, [("watch.pace = None;\n        let is_called = watch.watchers == 0 && watch.call();", "watch.pace = None;\n        let is_called = false;")], LEAVES),
    "busy-acceptor": (SERVER, [("        if is_due(looked, now, LOOK_MILLIS) {\n", "        if false && is_due(looked, now, LOOK_MILLIS) {\n")], "constant_arrivals_do_not_keep"),
    "long-stay": (SERVER, [("let millis = pool.look_after(Instant::try_now()?).min(left);", "let _ = pool.look_after(Instant::try_now()?); let millis = left;")], "the_acceptor_comes_back_early"),
    "never-allowed": (SERVER, [("            pool.call_on_demand(cpus.get(), limits.workers);\n", "")], WIRED),
    "wrong-loop": (POOL, [("if is_paced { self.work_as(&mut OnDemand::new(), spare) }", "if is_paced && spare == usize::MAX { self.work_as(&mut OnDemand::new(), spare) }")], WIRED),
    "allowed-everywhere": (SERVER, [("            pool.call_on_demand(cpus.get(), limits.workers);\n", "            pool.call_on_demand(1, limits.workers);\n")], WIRED),
}
# On which CPUs the tests of a control run.
CPUS = {"never-allowed": "0,1", "wrong-loop": "0,1"}
if __name__ == "__main__":
    name, *result = sys.argv[1:]
    if name == "cpus":
        print(CPUS.get(result[0], "0-3"))
        raise SystemExit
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

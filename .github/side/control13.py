"""Break one rule of calls on demand, then check that a test rejects it."""
import sys
from pathlib import Path

PACE, POOL, SERVER, LIB = Path("src/pool/pace.rt"), Path("src/pool.rt"), Path("src/server.rt"), Path("src/lib.rt")
RULES, SLOW, SOON = "workers_call_on_demand_only", "a_long_delay_ends_calls", "long_delays_that_come_back_soon"
AWAY, HELP, BEHIND = "workers_call_in_advance_after_nobody", "a_worker_calls_for_help", "a_worker_is_behind_only"
CALLS, LEAVES = "the_acceptor_calls_a_worker", "a_worker_takes_over"
TIME, ONLY = "the_time_of_the_application_counts", "only_the_handler_counts"
CLIENT, TELLS = "the_time_that_a_worker_waits_for_a_client", "a_worker_tells_the_others"
EXPIRED, DELAY, PAUSE = "workers_serve_the_requests_that_an_expired", "a_delay_lasts_from_its_first", "a_pause_lasts_until"
FEW, WIRED = "only_several_workers_on_few_cpus", "the_workers_of_a_busy_server_call_on_demand"
NOTE = "    pool::end_delay(&mut input.delay, dispatched, write_start);\n"
START = "        start_delay(&mut input.delay);\n"
GONE = "lease.connection.session.is_some() || lease.connection.deferred.is_some()"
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
    "no-slow-handler": (PACE, [("if worker.delayed >= SLOW_NANOS {", "if worker.delayed >= SLOW_NANOS * 1_000_000 {")], SLOW),
    "every-handler": (PACE, [("if worker.delayed >= SLOW_NANOS {", "if worker.delayed >= SLOW_NANOS - 1_000 {")], SLOW),
    "no-cap": (PACE, [(".min(MAX_ADVANCE_NANOS)", ".min(MAX_ADVANCE_NANOS * 1_000)")], SLOW),
    "last-delay": (PACE, [("self.nanos = self.nanos.saturating_add(nanos(end, start));", "self.nanos = nanos(end, start);")], SLOW),
    "delay-stays": (PACE, [("        mem::replace(&mut self.nanos, 0)\n", "        self.nanos\n")], DELAY),
    "later-start": (PACE, [("map_or(start, |since| since.min(start))", "unwrap_or(start)")], DELAY),
    "last-start": (PACE, [("    if delay.since.is_none() { delay.since = Instant::try_now().ok(); }\n", "    delay.since = Instant::try_now().ok();\n")], DELAY),
    "open-end": (PACE, [("        if let (Some(since), Some(now)) = (self.since.take(), now) { self.end(since, now); }\n", "        self.since = None;\n")], DELAY),
    "pause-restarts": (PACE, [("            if self.allowed.is_none() { self.allowed = Some(now); }\n            self.on", "            self.allowed = Some(now);\n            self.on")], PAUSE),
    "quiet-stays": (PACE, [("            self.on_demand_until = None;\n            self.allowed = None;\n", "            self.on_demand_until = None;\n")], SOON),
    "late-stays": (PACE, [("        self.on_demand_until = None;\n        self.allowed = None;\n    }\n", "        self.on_demand_until = None;\n    }\n")], SOON),
    "no-doubling": (PACE, [(AGAIN, "let again = lasted * 0;")], SOON),
    "always-doubling": (PACE, [(AGAIN, "let again = self.advance.saturating_mul(2).max(lasted * 0);")], SOON),
    "no-away": (PACE, [("if away >= AWAY_NANOS {", "if away >= AWAY_NANOS * 1_000_000 {")], AWAY),
    "every-away": (PACE, [("if away >= AWAY_NANOS {", "if away >= AWAY_NANOS - 1_000 {")], AWAY),
    "away-watched": (PACE, [("if self.on_demand_until.is_some() && watchers == 0 {", "if self.on_demand_until.is_some() && watchers < usize::MAX {")], AWAY),
    "old-absence": (PACE, [("            if self.on_demand_until.is_none() { self.left = Some(now); }\n", "")], AWAY),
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
    "never-timed": (PACE, [("fn delay(&self) -> Option<Delay> { Some(Delay::new()) }", "fn delay(&self) -> Option<Delay> { None }")], TIME),
    "no-time-buffered": (LIB, [(NOTE, "")], TIME),
    "no-time-refused": (LIB, [("        || below_cap && may_continue(), completion.as_ref());\n    drop(body);", "        || below_cap && may_continue(), completion.as_ref())?;\n    drop(body);"),
                              ("    match wire? {\n", "    match wire {\n")], TIME),
    "no-time-stream": (LIB, [("            pool::start_delay(&mut input.delay);\n            send_stream(", "            send_stream(")], TIME),
    "no-time-deferred": (POOL, [("    fn resume_deferred(&self, mut lease: Lease, input: &mut Input) {\n" + START, "    fn resume_deferred(&self, mut lease: Lease, input: &mut Input) {\n")], TIME),
    "no-time-suspend": (POOL, [("belongs to the application.\n" + START, "belongs to the application.\n")], TIME),
    "no-time-cancel": (POOL, [("    fn cancel(&self, lease: Lease, input: &mut Input) {\n" + START, "    fn cancel(&self, lease: Lease, _input: &mut Input) {\n")], TIME),
    "no-time-upgrade": (POOL, [("head: Vec<u8>, handler: EventHandler) {\n" + START, "head: Vec<u8>, handler: EventHandler) {\n")], TIME),
    "no-time-socket": (POOL, [("    fn serve_websocket(&self, mut lease: Lease, input: &mut Input) {\n" + START, "    fn serve_websocket(&self, mut lease: Lease, input: &mut Input) {\n")], TIME),
    "no-time-head": (LIB, [("        pool::start_delay(&mut self.delay);\n", "")], CLIENT),
    "no-time-body": (LIB, [("    if offset < length { pool::start_delay(&mut input.delay); }\n", "")], CLIENT),
    "no-time-write": (LIB, [("    if offset < wire.len() { pool::start_delay(delay); }\n", "    let _ = delay;\n")], CLIENT),
    "no-time-response": (LIB, [("matches!(next, Next::Request), &mut input.delay,", "matches!(next, Next::Request), &mut None,")], CLIENT),
    "no-time-completion": (POOL, [("wire.bytes(), reuse, &mut input.delay,", "wire.bytes(), reuse, &mut None,")], CLIENT),
    "time-of-claim": (POOL, [("                let claimed = self.claim(token);\n", "                start_delay(&mut input.delay);\n                let claimed = self.claim(token);\n")], ONLY),
    "time-of-release": (LIB, [("        Wire::Buffered(wire, next) => {\n", "        Wire::Buffered(wire, next) => {\n            pool::start_delay(&mut input.delay);\n")], ONLY),
    "not-asked": (POOL, [("        input.delay = worker.delay();\n", "        input.delay = None;\n")], TELLS),
    "not-told": (POOL, [("            worker.finish(now, &mut input.delay);\n", "            worker.finish(now, &mut None);\n")], TELLS),
    "no-look-away": (POOL, [("if " + GONE + " { self.look_away(); }", "if false && (" + GONE + ") { self.look_away(); }")], EXPIRED),
    "session-only": (POOL, [("if " + GONE + " {", "if lease.connection.session.is_some() {")], EXPIRED),
    "deferred-only": (POOL, [("if " + GONE + " {", "if lease.connection.deferred.is_some() {")], EXPIRED),
    "no-pause": (POOL, [("        pace.pause();\n", "        let _ = pace;\n")], EXPIRED),
    "pause-only": (POOL, [("        pace.pause();\n        self.fill_watch(watch);\n", "        pace.pause();\n")], EXPIRED),
    "no-call": (POOL, [("LOOK_MILLIS; }\n        self.fill_watch(watch);", "LOOK_MILLIS; }\n        drop(watch);")], CALLS),
    "no-end": (POOL, [("            .ok_or(io::ErrorKind::InvalidInput.into()));\n        self.stop_looking();\n", "            .ok_or(io::ErrorKind::InvalidInput.into()));\n")], LEAVES),
    "no-close": (POOL, [("        *self.gate.lock().unwrap() = None;\n        self.stop_looking();\n", "        *self.gate.lock().unwrap() = None;\n")], LEAVES),
    "stop-only": (POOL, [("watch.pace = None;\n        self.fill_watch(watch);", "watch.pace = None;\n        drop(watch);")], LEAVES),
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

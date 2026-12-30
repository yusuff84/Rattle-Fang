"""Break one rule of accepting in the workers in the version with both parts, then check that a test rejects it."""
import runpy
import sys
from pathlib import Path

POOL, SERVER, READINESS = Path("src/pool.rt"), Path("src/server.rt"), Path("src/readiness.rt")
ARM = "        self.announce(listener);\n        arrived\n"
TAKE = "        let taken = self.take_slot();\n        let Some(place) = taken else { return None };\n"
ACCEPT = "        let accepted = listener.accept();\n"
LEAVE = "        room.free.push(index);\n        if let Some(linger) = evicted { room.lingering.push_front(linger); }\n"
STEP = "                } else if token == LISTENER { self.serve_arrivals(worker, Duration::from_micros(TURN_MICROS), input); }\n"
OCCUPY = "        // Without a registration nobody sees what arrives, so `park` has to register the connection.\n        slot.missed = true;\n"
HOLD = "        let mut slot = self.slots[index].lock().unwrap();\n"
ENROLL = "        if !self.enroll(&mut lease) { return self.release(lease); }\n"
TIME = "            let now = time_after(input);\n"
OVER = "            let is_over = now.map_or(true, |now| now.duration_since(start) >= turn);\n"
MORE = "            next = if is_over { None } else { self.arrive() };\n"
SERVE = "            self.serve_as(worker, lease, input);\n" + TIME + OVER + MORE
SEEN = "                None => input.seen = now,\n"
CHECK = "        if !self.may_continue() { return None; }\n"
COUNTS = "        self.accepted.fetch_add(1, Ordering::Relaxed);\n        // Several arrivals"
ADMITS = "now: Instant) {\n        self.accepted.fetch_add(1, Ordering::Relaxed);\n"
LEAVES = "move || if pool.keeps_up(&mut goal) { Err(io::ErrorKind::WouldBlock.into()) } else { accept() };"
QUEUES = "        let mut now = now.map(|now| self.end_turn(now, turn));\n"
GATE = "        let has_to_queue = self.is_shared.load(Ordering::Relaxed) && self.has_followups.load(Ordering::Relaxed);\n"
COUNT = "        for _ in 0..self.count_arrivals().unwrap_or(0) {\n"
ACCEPTED = "            now = lease.connection.since;\n"
PARK = ACCEPTED + "            self.park(lease);\n"
ENDS_LINE = "            if now.duration_since(start) >= turn {\n"
GOES_ON = "                self.has_followups.store(true, Ordering::Relaxed);\n                break;\n"
ADMITS_REST = "        if outcome.is_ok() { self.admit_rest(); }\n"
LESS, ONE_TURN, TAKES_IN = "a_worker_looks_for_new_connections_after_a_turn", "a_worker_accepts_waiting_connections_for_one_turn", "a_stop_takes_in_the_connections"
FOLLOWS = "        if lease.connection.served != 0 && self.is_shared.load(Ordering::Relaxed) {\n"
BLOCKED = "a_blocked_handler_does_not_delay"
TURNS, ORDER = "a_worker_takes_new_connections_until_its_turn_ends", "a_request_that_waits_at_the_end_of_a_turn"
LOOKS, KEEPS, TELLS = "the_acceptor_accepts_only_what_has_waited", "workers_keep_up_if_they_accept", "a_listener_tells_how_many"
LINE, ARRIVAL = "new_connections_wait_in_line_only", "new_connections_wait_in_the_order"
FULL = "a_worker_leaves_a_connection_without_a_free_slot"
FAILS = "a_worker_leaves_a_failed_listener"
FIRST, STOPS = "a_worker_serves_every_new_connection", "no_worker_accepts_after"
EMPTY, SOON = "a_report_without_a_connection", "a_connection_can_suspend_or_upgrade"
REST = "count_waiting(&listener).unwrap_or(self.slots.len()) {"
ENDS = "admission_ends_after_an_accept"
RULE = "    matches!(cpus, Some(cpus) if cpus <= 3 && workers >= cpus)\n"
ONLY = "the_workers_accept_only_on_few_cpus"
SWEEP, BACK = "workers_keep_the_limit_of_connections", "a_connection_gets_the_slot_that_a_worker_gives_back"
# On which CPUs the tests of a control run.
CPUS = {}
# file, [(old, new)], name of a test that must fail
CONTROLS = {
    "none": None,
    "no-step": (POOL, [(STEP, "                } else if token == LISTENER { }\n")], "workers_accept_and_answer"),
    "no-serve": (POOL, [(SERVE, SERVE.replace("self.serve_as(worker, lease, input)", "let _ = &input;\n            self.release(lease)"))], "workers_accept_and_answer"),
    "no-turns": (POOL, [(MORE, "            let _ = is_over;\n            next = self.arrive();\n")], TURNS),
    "yields-only": (POOL, [(MORE, "            if is_over { thread::yield_now(); }\n            next = self.arrive();\n")], ORDER),
    "turn-is-over": (POOL, [(OVER, OVER.replace("turn)", "turn.min(Duration::ZERO))"))], TURNS),
    "seen-too-early": (POOL, [(SEEN, "                None => input.seen = now.map(|_| start),\n")], TURNS),
    "no-rearm": (POOL, [(ARM, "        arrived\n")], TURNS),
    "waits-for-handler": (POOL, [(ARM, "        arrived\n"), (SERVE, SERVE.replace("input);\n", "input);\n            let _ = self.arrivals.read().unwrap().as_ref().map(|listener| self.readiness.arm_lasting(listener.as_raw_fd(), LISTENER));\n", 1))], BLOCKED),
    "one-each": (POOL, [(MORE, MORE.replace("is_over", "is_over || !input.bytes.is_empty()"))], FIRST),
    "others-wait": (POOL, [(MORE, MORE + "            if let Some(lease) = next.take() { self.park(lease); }\n")], FIRST),
    # Whether the workers keep up.
    "counts-nothing": (POOL, [(COUNTS, "        self.accepted.fetch_add(0, Ordering::Relaxed);\n        // Several arrivals")], KEEPS),
    "counts-twice": (POOL, [(COUNTS, COUNTS.replace("fetch_add(1", "fetch_add(2"))], KEEPS),
    "counts-attempts": (POOL, [(TAKE, "        self.accepted.fetch_add(1, Ordering::Relaxed);\n" + TAKE)], FULL),
    "acceptor-uncounted": (POOL, [(ADMITS, ADMITS.replace("fetch_add(1", "fetch_add(0"))], KEEPS),
    "old-goal": (POOL, [("        *goal = accepted + waiting;\n", "        *goal = (*goal).max(waiting);\n")], KEEPS),
    "no-goal": (POOL, [("        *goal = accepted + waiting;\n", "        let _ = waiting;\n")], FULL),
    "one-late": (POOL, [("        if accepted < *goal { return false; }\n", "        if accepted + 1 < *goal { return false; }\n")], KEEPS),
    "one-early": (POOL, [("        if accepted < *goal { return false; }\n", "        if accepted <= *goal { return false; }\n")], KEEPS),
    "blind": (POOL, [("let Some(waiting) = self.count_arrivals() else { return false };", "let Some(waiting) = self.count_arrivals() else { return true };")], FAILS),
    "takes-all": (SERVER, [(LEAVES, "move || { let _ = pool.keeps_up(&mut goal); accept() };")], LOOKS),
    "takes-none": (SERVER, [(LEAVES, LEAVES.replace("pool.keeps_up(&mut goal)", "pool.keeps_up(&mut goal) || !stop.load(Ordering::Acquire)"))], LOOKS),
    "other-field": (READINESS, [("[info[24], info[25], info[26], info[27]]", "[info[28], info[29], info[30], info[31]]")], TELLS),
    "never-tells": (READINESS, [("    if limit == 0 { return None; }\n", "    if limit != 0 { return None; }\n")], TELLS),
    "always-tells": (READINESS, [("    if limit == 0 { return None; }\n", "    let _ = limit;\n")], TELLS),
    # The order of new connections and requests on open ones.
    "never-queues": (POOL, [(QUEUES, "        let mut now = now;\n")], LINE),
    "always-queues": (POOL, [(GATE, GATE.replace(" && self.has_followups.load(Ordering::Relaxed)", ""))], LESS),
    "queues-one": (POOL, [(COUNT, COUNT.replace("unwrap_or(0)", "unwrap_or(0).min(1)"))], ARRIVAL),
    "endless-turn": (POOL, [(ENDS_LINE, ENDS_LINE.replace(">= turn", ">= turn.max(Duration::from_secs(60))"))], ONE_TURN),
    "forgets-others": (POOL, [(GOES_ON, "                break;\n")], ONE_TURN),
    "old-turn": (POOL, [(ACCEPTED, "            now = lease.connection.since.min(start);\n")], LESS),
    "stays-marked": (POOL, [("        self.has_followups.store(false, Ordering::Relaxed);\n", "")], LINE),
    "never-marks": (POOL, [(FOLLOWS, FOLLOWS.replace("!= 0", "== usize::MAX"))], LINE),
    "marks-first": (POOL, [(FOLLOWS, FOLLOWS.replace("lease.connection.served != 0 && ", ""))], LINE),
    "not-shared": (POOL, [("        self.is_shared.store(true, Ordering::Relaxed);\n", "")], LINE),
    "stays-in-loop": (POOL, [("            while !self.is_shared.load(Ordering::Relaxed) {\n", "            loop {\n")], LINE),
    "reversed": (POOL, [(PARK, PARK.replace("            self.park(lease);\n", "            if let Some(next) = self.arrive() { self.park(next); }\n            self.park(lease);\n"))], ARRIVAL),
    # The connections that wait when the server stops.
    "rest-refused": (POOL, [(ADMITS_REST, "")], TAKES_IN),
    "rest-after-failure": (POOL, [(ADMITS_REST, "        self.admit_rest();\n")], STOPS),
    "rest-of-one": (POOL, [(REST, REST.replace(" {", ".min(1) {"))], TAKES_IN),
    "rest-uncounted": (POOL, [(REST, REST.replace("self.slots.len()", "0"))], "a_stop_takes_in_a_connection_that_the_kernel"),
    "silent-sweep": (POOL, [("        if let Some(listener) = self.arrivals.read().unwrap().as_ref() { self.announce(listener); }\n", "")], SWEEP),
    "after-stop": (POOL, [(CHECK + TAKE, TAKE)], STOPS),
    "keep-listener": (POOL, [("        *self.arrivals.write().unwrap() = None;\n", "")], STOPS),
    "ends-at-once": (POOL, [("        *self.arrivals.write().unwrap() = None;\n", "        if let Ok(mut arrivals) = self.arrivals.try_write() { *arrivals = None; }\n")], ENDS),
    "accepts-unguarded": (POOL, [("        let arrivals = self.arrivals.read().unwrap();\n        let listener = arrivals.as_ref()?;\n        if !self.may_continue()", "        let arrivals = self.arrivals.read().unwrap().clone();\n        let listener = arrivals.as_ref()?;\n        if !self.may_continue()")], ENDS),
    "reports-again": (READINESS, [("        self.register(fd, READABLE | PEER_CLOSED | EVERY_ARRIVAL, token | LASTING_TOKEN)\n", "        self.register(fd, READABLE | PEER_CLOSED, token | LASTING_TOKEN)\n")], TURNS),
    "lose-slot": (POOL, [(LEAVE, LEAVE.split("\n", 1)[1])], EMPTY),
    "lose-linger": (POOL, [(LEAVE, LEAVE.split("\n", 1)[0] + "\n        let _ = evicted;\n")], EMPTY),
    "accept-before-slot": (POOL, [(TAKE + ACCEPT, ACCEPT + TAKE)], "a_worker_leaves_a_connection_without_a_free_slot"),
    "keeps-slot": (POOL, [("                self.leave_slot(place);\n                return None;\n", "                let _ = place;\n                return None;\n")],
                   FAILS),
    "late-clock": (POOL, [("Some(self.occupy(place, stream, Some(peer), now))", "Some(self.occupy(place, stream, Some(peer), now.checked_add(self.config.read_timeout).unwrap()))")],
                   "a_silent_connection_expires"),
    "suspend-unregistered": (POOL, [("reply: Box<crate::suspend::Reply>) {\n" + ENROLL.replace("release", "cancel"), "reply: Box<crate::suspend::Reply>) {\n")], SOON),
    "upgrade-unregistered": (POOL, [("handler: EventHandler) {\n        self.cover();\n" + ENROLL, "handler: EventHandler) {\n        self.cover();\n")], SOON),
    "completion-unregistered": (POOL, [("reply: Box<completion::Reply>) {\n" + ENROLL, "reply: Box<completion::Reply>) {\n")],
                                "a_connection_can_wait_for_a_completion_before"),
    "unregistered": (POOL, [(OCCUPY, "")],
                     "a_connection_can_wait_for_the_first_time"),
    "sweep-hides": (POOL, [("            room.held = room.lingering.len();\n", "")], SWEEP),
    "sweep-blocks": (POOL, [("if is_full && room.held != 0 { return None; }", "if room.held != 0 { return None; }")], SWEEP),
    "sweep-stays": (POOL, [("        room.held = 0;\n", "")], SWEEP),
    "refuses-at-once": (POOL, [("            taken = self.take_slot();\n", "            taken = None;\n")], BACK),
    "no-wait": (POOL, [("            let _accepting = self.arrivals.write().unwrap();\n", "")], BACK),
    "early-release": (POOL, [("            let _accepting = self.arrivals.write().unwrap();\n", "            drop(self.arrivals.write().unwrap());\n")], BACK),
    # On which servers the workers accept.
    "two-cpus": (SERVER, [(RULE, RULE.replace("<= 3", "<= 2"))], ONLY),
    "four-cpus": (SERVER, [(RULE, RULE.replace("<= 3", "<= 4"))], ONLY),
    "few-workers": (SERVER, [(RULE, RULE.replace(" && workers >= cpus", " && workers >= 1"))], ONLY),
    "more-workers": (SERVER, [(RULE, RULE.replace("workers >= cpus", "workers > cpus"))], ONLY),
    "unknown-cpus": (SERVER, [(RULE, RULE.replace("matches!", "cpus.is_none() || matches!"))], ONLY),
    "no-server": (SERVER, [(RULE, RULE.replace("matches!", "cpus.is_none() && !matches!"))], ONLY),
    "stays-with-acceptor": (SERVER, [("    let is_shared = workers_accept(cpus, limits.workers);\n", "    let is_shared = workers_accept(cpus, limits.workers) && cpus.is_none();\n")], "a_server_on_one_cpu_leaves"),
    "never-shared": (SERVER, [("shared.map_or(Ok(()), |listener| pool.share(listener))", "shared.map_or(Ok(()), |_| Ok(()))")], "a_shared_listener_serves"),
}

# The faults of calls on demand in the file that master has changed since they were tested.
CONTROLS.update({name: control for name, control in runpy.run_path(str(Path(__file__).with_name("control168.py")))["CONTROLS"].items()
                 if control and control[0] == Path("src/lib.rt")})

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

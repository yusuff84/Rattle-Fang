"""Break one rule of accepting in the workers, then check that a test rejects it."""
import sys
from pathlib import Path

POOL, SERVER = Path("src/pool.rt"), Path("src/server.rt")
ARM = "        let _ = self.readiness.arm_lasting(listener.as_raw_fd(), LISTENER);\n"
TAKE = "            let taken = self.take_slot();\n            let Some(place) = taken else { return first };\n"
ACCEPT = "            let accepted = listener.accept();\n"
LEAVE = "        room.free.push(index);\n        if let Some(linger) = evicted { room.lingering.push_front(linger); }\n"
STEP = "                } else if token == LISTENER { self.serve_arrival(input); }\n"
OCCUPY = "        // Without a registration nobody sees what arrives, so `park` has to register the connection.\n        slot.missed = true;\n"
HOLD = "        let mut slot = self.slots[index].lock().unwrap();\n"
ENROLL = "        if !self.enroll(&mut lease) { return self.release(lease); }\n"
SHARE = "                    if first.is_none() { first = Some(lease); } else { self.park(lease); }\n"
LOOP = "        for _ in 0..ARRIVALS {\n"
FIRST, BOUND, STOPS = "a_worker_serves_the_first_new_connection", "a_worker_accepts_a_bounded_number", "no_worker_accepts_after"
EMPTY, SOON = "a_report_without_a_connection", "a_connection_can_suspend_or_upgrade"
SWEEP, BACK = "workers_keep_the_limit_of_connections", "a_connection_gets_the_slot_that_a_worker_gives_back"
# On which CPUs the tests of a control run.
CPUS = {}
# file, [(old, new)], name of a test that must fail
CONTROLS = {
    "none": None,
    "no-step": (POOL, [(STEP, "                }\n")], "workers_accept_and_answer"),
    "no-serve": (POOL, [("        if let Some(lease) = arrived { self.serve(lease, input); }\n", "        let _ = input;\n        if let Some(lease) = arrived { self.release(lease); }\n")], "workers_accept_and_answer"),
    "no-rearm": (POOL, [(ARM, "")], BOUND),
    "no-limit": (POOL, [(LOOP, "        loop {\n"), (ARM + "        first\n", "")], BOUND),
    "one-each": (POOL, [(LOOP, "        for _ in 0..1 {\n")], FIRST),
    "serves-last": (POOL, [(SHARE, "                    if let Some(earlier) = first.take() { self.park(earlier); }\n                    first = Some(lease);\n")], FIRST),
    "others-wait": (POOL, [(SHARE, "                    return Some(lease);\n")], "a_blocked_handler_does_not_delay"),
    "after-stop": (POOL, [("            if !self.may_continue() { return first; }\n" + TAKE, TAKE)], STOPS),
    "keep-listener": (POOL, [("        *self.arrivals.write().unwrap() = None;\n", "")], STOPS),
    "lose-slot": (POOL, [(LEAVE, LEAVE.split("\n", 1)[1])], EMPTY),
    "lose-linger": (POOL, [(LEAVE, LEAVE.split("\n", 1)[0] + "\n        let _ = evicted;\n")], EMPTY),
    "accept-before-slot": (POOL, [(TAKE + ACCEPT, ACCEPT + TAKE)], "a_worker_leaves_a_connection_without_a_free_slot"),
    "late-clock": (POOL, [("let lease = self.occupy(place, stream, Some(peer), now);\n", "let lease = self.occupy(place, stream, Some(peer), now.checked_add(self.config.read_timeout).unwrap());\n")],
                   "a_silent_connection_expires"),
    "suspend-unregistered": (POOL, [("reply: Box<crate::suspend::Reply>) {\n" + ENROLL, "reply: Box<crate::suspend::Reply>) {\n")], SOON),
    "upgrade-unregistered": (POOL, [("handler: EventHandler) {\n" + ENROLL, "handler: EventHandler) {\n")], SOON),
    "completion-unregistered": (POOL, [("reply: Box<completion::Reply>) {\n" + ENROLL, "reply: Box<completion::Reply>) {\n")],
                                "a_connection_can_wait_for_a_completion_before"),
    "unregistered": (POOL, [(HOLD + OCCUPY, HOLD.replace("mut ", ""))],
                     "a_connection_can_wait_for_the_first_time"),
    "sweep-hides": (POOL, [("            room.held = room.lingering.len();\n", "")], SWEEP),
    "sweep-blocks": (POOL, [("if is_full && room.held != 0 { return None; }", "if room.held != 0 { return None; }")], SWEEP),
    "sweep-stays": (POOL, [("        room.held = 0;\n", "")], SWEEP),
    "refuses-at-once": (POOL, [("            taken = self.take_slot();\n", "            taken = None;\n")], BACK),
    "no-wait": (POOL, [("            let _accepting = self.arrivals.write().unwrap();\n", "")], BACK),
    "early-release": (POOL, [("            let _accepting = self.arrivals.write().unwrap();\n", "            drop(self.arrivals.write().unwrap());\n")], BACK),
    "never-shared": (SERVER, [("shared.map_or(Ok(()), |listener| pool.share(listener))", "shared.map_or(Ok(()), |_| Ok(()))")], "a_shared_listener_serves"),
}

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

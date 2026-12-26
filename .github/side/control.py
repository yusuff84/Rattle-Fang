"""Break one rule of accepting in the workers, then check that a test rejects it."""
import sys
from pathlib import Path

POOL, SERVER = Path("src/pool.rt"), Path("src/server.rt")
ARM = "                    let _ = self.readiness.arm_lasting(listener.as_raw_fd(), LISTENER);\n"
ARRIVED = "                if let Some(lease) = arrived { self.serve(lease, input); }\n"
ENROLL = "                    if !self.enroll(&mut lease) { return self.release(lease); }\n"
LEAVE = "        room.free.push(index);\n        if let Some(linger) = evicted { room.lingering.push_front(linger); }\n"
# file, [(old, new)], name of a test that must fail
CONTROLS = {
    "none": None,
    "no-step": (POOL, [("            Ok(Some(LISTENER)) => {\n                let arrived = self.arrive();\n" + ARRIVED + "            }\n", "")],
                "workers_accept_and_answer"),
    "no-rearm": (POOL, [(ARM, "")], "connections_that_share_a_report"),
    "after-handler": (POOL, [(ARM, ""), (ARRIVED, ARRIVED + "                if let Some(listener) = self.arrivals.read().unwrap().as_ref() "
                      "{ let _ = self.readiness.arm_lasting(listener.as_raw_fd(), LISTENER); }\n")], "a_blocked_handler_does_not_delay"),
    "after-stop": (POOL, [("        while self.may_continue() {\n            match (listener.accept()", "        loop {\n            match (listener.accept()")],
                   "no_worker_accepts_after"),
    "keep-listener": (POOL, [("        *self.arrivals.write().unwrap() = None;\n", "")], "no_worker_accepts_after"),
    "lose-slot": (POOL, [(LEAVE, LEAVE.split("\n", 1)[1])], "a_report_without_a_connection"),
    "lose-linger": (POOL, [(LEAVE, LEAVE.split("\n", 1)[0] + "\n        let _ = evicted;\n")], "a_report_without_a_connection"),
    "accept-before-slot": (POOL, [("        let place = self.take_slot()?;\n        while self.may_continue() {\n            match (listener.accept(), Instant::try_now()) {\n"
                                   "                (Ok((stream, peer)), Ok(now)) => {\n",
                                   "        while self.may_continue() {\n            match (listener.accept(), Instant::try_now()) {\n"
                                   "                (Ok((stream, peer)), Ok(now)) => {\n                    let place = self.take_slot()?;\n"),
                                  ("                _ => break,\n            }\n        }\n        self.leave_slot(place);\n", "                _ => break,\n            }\n        }\n")],
                           "a_worker_leaves_a_connection_without_a_free_slot"),
    "suspend-unregistered": (POOL, [("                Next::Deferred(reply) => {\n" + ENROLL, "                Next::Deferred(reply) => {\n")],
                             "a_connection_can_suspend_or_upgrade"),
    "upgrade-unregistered": (POOL, [(ENROLL + "                    return self.upgrade(", "                    return self.upgrade(")],
                             "a_connection_can_suspend_or_upgrade"),
    "unregistered": (POOL, [("if is_http && connection.registered && connection.drained && !missed {", "if is_http && connection.drained && !missed {")],
                     "a_connection_can_wait_for_the_first_time"),
}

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
    if control is None:
        ok = status == 0
    else:
        # The code must build and pass the prover, and the test must be the one that fails.
        passed = any(line.startswith("ok ") and control[2] in line for line in log.splitlines())
        ok = status != 0 and control[2] in log and not passed and "goals that" not in log and "panicked" in log
    print(name, "status", status, "expected", control and control[2], "->", "ok" if ok else "WRONG")
    if not ok:
        print(log[-6000:])
    raise SystemExit(not ok)

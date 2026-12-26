"""Break one rule of accepting in the workers, then check that a test rejects it."""
import sys
from pathlib import Path

POOL = Path("src/pool.rt")
ARM = "        let _ = self.readiness.arm_lasting(listener.as_raw_fd(), LISTENER);\n"
TAKE = "            let taken = self.take_slot();\n            let Some(place) = taken else { return };\n"
ACCEPT = "            let accepted = listener.accept();\n"
LEAVE = "        room.free.push(index);\n        if let Some(linger) = evicted { room.lingering.push_front(linger); }\n"
STEP = "            Ok(Some(LISTENER)) => self.arrive(),\n"
# file, [(old, new)], name of a test that must fail
CONTROLS = {
    "none": None,
    "no-step": (POOL, [(STEP, "")], "workers_accept_and_answer"),
    "no-rearm": (POOL, [(ARM, "")], "a_worker_accepts_a_bounded_number"),
    "no-limit": (POOL, [("        for _ in 0..ARRIVALS {\n", "        loop {\n"), (ARM, "")], "a_worker_accepts_a_bounded_number"),
    "one-each": (POOL, [("        for _ in 0..ARRIVALS {\n", "        for _ in 0..1 {\n")], "new_connections_wait_for_their_turn"),
    "after-stop": (POOL, [("            if !self.may_continue() { return; }\n" + TAKE, TAKE)], "no_worker_accepts_after"),
    "keep-listener": (POOL, [("        *self.arrivals.write().unwrap() = None;\n", "")], "no_worker_accepts_after"),
    "lose-slot": (POOL, [(LEAVE, LEAVE.split("\n", 1)[1])], "a_report_without_a_connection"),
    "lose-linger": (POOL, [(LEAVE, LEAVE.split("\n", 1)[0] + "\n        let _ = evicted;\n")], "a_report_without_a_connection"),
    "accept-before-slot": (POOL, [(TAKE + ACCEPT, ACCEPT + TAKE)], "a_worker_leaves_a_connection_without_a_free_slot"),
    "late-clock": (POOL, [("self.occupy(place, stream, Some(peer), now),\n", "self.occupy(place, stream, Some(peer), now.checked_add(self.config.read_timeout).unwrap()),\n")],
                   "a_silent_connection_expires"),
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

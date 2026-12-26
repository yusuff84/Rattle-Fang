"""Break one rule of the sweep deadline, then check that exactly the expected gate rejects it."""
import sys
from pathlib import Path

POOL, POLICY = Path("src/pool.rt"), Path("src/pool/due_policy.rt")
STORE = "            self.due.store(u64::MAX, Ordering::Release);\n"
LOOP = """            for index in 0..self.slots.len() {
                let expired = self.expire(index, now);
                if let Some(lease) = expired { self.finish(lease); }
            }
"""
SPECIAL = "            0 // These have deadlines of their own, so every sweep looks at them.\n"
DURING, IN_TIME = "a_connection_that_parks_during_a_sweep_keeps_its_time", "deferred_replies_and_sessions_end_in_time"
# file, old, new, text of the expected failure
CONTROLS = {
    "none": None,
    "equivalent": (POLICY, "!may_continue || due <= now", "!may_continue || now >= due", None),
    "late-reset": (POOL, STORE + LOOP, LOOP + STORE, DURING),
    "late-reset-again": (POOL, STORE + LOOP, STORE + LOOP + STORE, DURING),
    "forget-kept": (POOL, "                if !is_over { self.expect(connection); }\n", "", "FAILED"),
    "forget-parked": (POOL, "                self.expect(&connection);\n                slot.parked = Some(connection);\n                return;\n            }\n            let wants_write",
                      "                slot.parked = Some(connection);\n                return;\n            }\n            let wants_write", DURING),
    "forget-special": (POOL, SPECIAL, "            u64::MAX\n", IN_TIME),
    "forget-suspended": (POOL, "            self.expect(&lease.connection);\n", "", IN_TIME),
    "ignore-stop": (POOL, "self.due.load(Ordering::Acquire), self.may_continue());", "self.due.load(Ordering::Acquire), true);", "a_stop_ends_only"),
    "wrong-minimum": (POLICY, "idle <= read", "idle >= read", "due_policy-first_visit"),
    "late-comparison": (POLICY, "due <= now", "due < now", "due_policy-needs_visit"),
    "wrapped-time": (POLICY, "    if time > 18446744073709551615 { return 18446744073709551615; }\n", "", "due_policy"),
}

name, *result = sys.argv[1:]
control = CONTROLS[name]
if not result:
    if control:
        path, old, new, _ = control
        text = path.read_text()
        if text.count(old) != 1:
            raise SystemExit(f"{name}: {text.count(old)} matches")
        path.write_text(text.replace(old, new))
else:
    status, log = int(result[0]), Path(result[1]).read_text(errors="replace")
    expected = control[3] if control else None
    if expected is None:
        ok = status == 0
    else:
        is_proof = control[0] == POLICY
        # A proof control must fail in the prover. The others must pass it and fail in a test.
        passed = any(line.startswith("ok ") and expected in line for line in log.splitlines())
        ok = status != 0 and expected in log and not passed and (("goals that" in log) if is_proof else ("goals that" not in log and "panicked" in log))
    print(name, "status", status, "expected", expected, "->", "ok" if ok else "WRONG")
    if not ok:
        print(log[-6000:])
    raise SystemExit(not ok)

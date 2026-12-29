"""Break one rule of the sweep deadline, then check that exactly the expected gate rejects it."""
import sys
from pathlib import Path

POOL, POLICY = Path("src/pool.rt"), Path("src/pool/due_policy.rt")
STORE = "            self.due_ms.store(u64::MAX, Ordering::Release);\n"
LOOP = """            for index in 0..self.slots.len() {
                let expired = self.expire(index, now, sample, &mut observed, &mut recent);
                if let Some(lease) = expired { self.finish(lease); }
            }
"""
SPECIAL = "        let first_ms = if connection.deferred.is_some() || connection.session.is_some() {\n            0 // These have"
MARK = "                if mem::replace(&mut slot.swept, false) { self.expect(&slot, &connection); }\n"
SWEPT = "        slot.swept = slot.parked.is_none();\n"
ARMED = """                connection.registered = true;
                self.expect(&slot, &connection);
                slot.parked = Some(connection);
"""
PARK_LOCK = "        let mut slot = self.slots[index].lock().unwrap();\n        // Holding the slot keeps the descriptor"
SUSPEND = "token).is_ok() {\n            self.expect(&slot, &lease.connection);\n"
SUSPEND_LOCK = "        // A stale event from the previous registration cannot match this wait.\n"
COMPLETION = "\n                self.expect(&slot, &lease.connection);\n                slot.parked"
COMPLETION_LOCK = """registered: false };
        let mut slot = self.slots[lease.index].lock().unwrap();
        let valid = identity::same_turn(slot.turn, lease.turn) && self.may_continue()
"""
BUSY = "\n                            self.expect(&slot, &lease.connection);\n"
EXPECT = "self.expect(&slot, &connection);\n"
DURING = "a_connection_that_parks_during_a_sweep_keeps_its_time"
HELD = "a_connection_that_a_worker_holds_during_a_sweep_still_expires"
FIRST = "a_new_connection_can_expire_before_the_ones_that_already_wait"
IN_TIME = "deferred_replies_and_sessions_end_in_time"
WAKEABLE = "scheduled_check_covers_first_read_and_followup_wait"
REFUSED = "src/pool.rt"  # The compiler must refuse these.
REPLY = "a_completion_that_waits_during_a_sweep_ends_at_its_deadline_or_a_stop"


def without(text, line):
    return text.replace(line, "")


# file, replacements, the tests that must fail or the proof that must
CONTROLS = {
    "none": None,
    "equivalent": (POLICY, [("!may_continue || due_ms <= now_ms", "!may_continue || now_ms >= due_ms")], None),
    "late-reset": (POOL, [(STORE + LOOP, LOOP + STORE)], [DURING, REPLY]),
    "late-reset-again": (POOL, [(STORE + LOOP, STORE + LOOP + STORE)], [DURING, REPLY]),
    "forget-kept": (POOL, [("                if !is_over { self.expect(&slot, connection); }\n", "")], [IN_TIME]),
    "always-tell": (POOL, [(MARK, "                " + EXPECT)], None),
    "forget-drained": (POOL, [(MARK, "")], [DURING, HELD]),
    "forget-mark": (POOL, [(SWEPT, "")], [DURING, HELD]),
    "opposite-mark": (POOL, [(SWEPT, SWEPT.replace("is_none", "is_some"))], [DURING, HELD]),
    "early-mark": (POOL, [(SWEPT, ""), ("        slot.missed = false;\n        slot.turn != identity::EXHAUSTED", "        slot.missed = false;\n        slot.swept = true;\n        slot.turn != identity::EXHAUSTED")], [DURING, HELD]),
    "forget-armed": (POOL, [(ARMED, without(ARMED, "                " + EXPECT))], [DURING, HELD, FIRST]),
    "marked-armed": (POOL, [(ARMED, ARMED.replace(EXPECT, "if slot.swept { self.expect(&slot, &connection); }\n"))], [FIRST]),
    "forget-special": (POOL, [(SPECIAL, SPECIAL.replace("            0 //", "            u64::MAX //"))], [IN_TIME, REPLY]),
    "forget-session": (POOL, [(SPECIAL, SPECIAL.replace(" || connection.session.is_some()", ""))], [IN_TIME]),
    "forget-deferred": (POOL, [(SPECIAL, SPECIAL.replace("connection.deferred.is_some() || ", ""))], [IN_TIME, REPLY]),
    "never-earlier": (POOL, [("if first_ms < self.due_ms.load(Ordering::Acquire) {", "if self.due_ms.load(Ordering::Acquire) == u64::MAX {")], [FIRST]),
    "forget-suspended": (POOL, [(SUSPEND, "token).is_ok() {\n")], [IN_TIME]),
    "forget-completion": (POOL, [(COMPLETION, "\n                slot.parked")], [REPLY]),
    "forget-busy": (POOL, [(BUSY, "\n")], [REPLY]),
    "ordinary-completion": (POOL, [("connection.deferred.is_some() || connection.session.is_some() {\n            0 //",
                                    "matches!(connection.deferred.as_deref(), Some(Pending::Legacy(_))) || connection.session.is_some() {\n            0 //")], [REPLY]),
    "unlocked-park": (POOL, [(MARK, ""), (ARMED, without(ARMED, "                " + EXPECT)),
                             (PARK_LOCK, "        " + EXPECT + PARK_LOCK)], REFUSED),
    "unlocked-suspend": (POOL, [(SUSPEND, "token).is_ok() {\n"), (SUSPEND_LOCK, "        self.expect(&slot, &lease.connection);\n" + SUSPEND_LOCK)], REFUSED),
    "unlocked-completion": (POOL, [(COMPLETION, "\n                slot.parked"),
                                   (COMPLETION_LOCK, COMPLETION_LOCK.replace("        let mut slot", "        self.expect(&slot, &lease.connection);\n        let mut slot"))], REFUSED),
    "no-guard": (POOL, [(BUSY, BUSY.replace("&slot, ", ""))], REFUSED),
    "released-park": (POOL, [(ARMED, ARMED.replace("                " + EXPECT, "                drop(slot);\n                " + EXPECT)
                                     .replace("slot.parked", "self.slots[index].lock().unwrap().parked"))], REFUSED),
    "skip-wakeable": (POOL, [("        let is_due = sample\n            || due_policy::needs_visit(", "        let is_due = due_policy::needs_visit(")], [WAKEABLE]),
    "ignore-stop": (POOL, [("self.due_ms.load(Ordering::Acquire), self.may_continue());", "self.due_ms.load(Ordering::Acquire), true);")], ["a_stop_ends_only"]),
    "wrong-minimum": (POLICY, [("idle_ms <= read_ms", "idle_ms >= read_ms")], ["due_policy-first_visit"]),
    "late-comparison": (POLICY, [("due_ms <= now_ms", "due_ms < now_ms")], ["due_policy-needs_visit"]),
    "wrapped-time": (POLICY, [("    if time_ms > 18446744073709551615 { return 18446744073709551615; }\n", "")], ["due_policy"]),
}


def change(root, control):
    path, edits, _ = control
    text = (root / path).read_text()
    for old, new in edits:
        if text.count(old) != 1:
            raise SystemExit(f"{text.count(old)} matches of {old!r}")
        text = text.replace(old, new)
    (root / path).write_text(text)


if __name__ == "__main__":
    name, *result = sys.argv[1:]
    control = CONTROLS[name]
    if not result:
        if control:
            change(Path("."), control)
        raise SystemExit
    status, log = int(result[0]), Path(result[1]).read_text(errors="replace")
    expected = control[2] if control else None
    if expected is None:
        ok = status == 0
    elif expected == REFUSED:
        lines = [line for line in log.splitlines() if "error" in line or REFUSED in line]
        print("\n".join(lines[:12]))
        ok = status != 0 and "goals that" not in log and "panicked" not in log and "test result" not in log and any(REFUSED in line for line in lines)
    else:
        is_proof = control[0] == POLICY
        lines = log.splitlines()
        # A proof control must fail in the prover. The others must pass it and fail in every named test.
        missed = [text for text in expected if text not in log or any(line.startswith("ok ") and text in line for line in lines)]
        ok = status != 0 and not missed and (("goals that" in log) if is_proof else ("goals that" not in log and "panicked" in log))
        print("not rejected by", missed)
    print(name, "status", status, "expected", expected, "->", "ok" if ok else "WRONG")
    if not ok:
        print(log[-6000:])
    raise SystemExit(not ok)

"""Break a rule about late counts, surprises or the end of the pool, then check that a test rejects it."""
import sys
from pathlib import Path

PACE, POOL = Path("src/pool/pace.rt"), Path("src/pool.rt")
# The end of the pool, and the requests behind a deferred response.
WAKE = "        self.watch.lock().unwrap().pace = None;\n        self.call.notify_one();\n"
BEHIND = "        let crew = self.crew(true);\n        self.exchange(crew.as_ref(), lease, input, followup);\n"
# The count.
DUE = "        if now < self.next_count { return; }\n"
TIME = "        let time = (now - self.next_count).saturating_add(COUNT_NANOS);\n"
ENOUGH = "        let enough = (time / COUNT_NANOS).saturating_mul(u64::from(many_overlaps(self.cpus)));\n"
FEW = "        if u64::from(self.overlaps) < enough { self.on_demand_from = u64::MAX; }\n"
AGAIN = "        else if self.on_demand_from == u64::MAX { self.on_demand_from = now.max(self.in_advance_until); }\n"
RESET = "        self.overlaps = 0;\n        self.share_work(time);\n"
NEXT = "        self.next_count = now.saturating_add(COUNT_NANOS);\n"
TAKEN = "        self.taken = self.taken.max(now);\n"
# The surprise.
WAITED = "        let time = now.saturating_sub(start.max(self.taken));\n"
NOTICED = "        let noticed = if self.surprised >= start { now.saturating_sub(start) } else { 0 };\n"
IF = "        if is_unwatched && self.is_on_demand(now) && is_slow(time) {\n"
FACTOR = "            let factor = if now - self.on_demand_from < self.advance { SOON_FACTOR } else { 1 };\n"
RETURN = "            self.surprised = now;\n            return noticed.max(time);\n"
LAST = "        }\n        noticed\n    }\n"
LOOK = "        if is_unwatched && self.taken != 0 && now.saturating_sub(self.taken) >= AWAY_NANOS {\n"
AWAYS = "            self.surprise(self.taken, now, true);\n"
SEEN = "        if !worker.only_looks && is_unwatched { self.surprised = now; }\n"

END = "a_resting_worker_ends_with_the_pool_although_the_others_have_failed"
DEFERRED = "a_worker_measures_every_request_behind_a_deferred_response"
BURST = "a_burst_that_is_long_over_does_not_start_calls_on_demand"
LATEST = "the_last_report_is_the_one_with_the_latest_time"
PART = "a_slow_request_has_a_part_in_every_surprise_since_its_start"
OVERLAPS = "workers_call_on_demand_only_with_many_overlaps"
SHARE = "as_many_workers_go_on_as_the_load_needs"
AWAY = "workers_call_in_advance_after_nobody_has_waited_for_a_while"
LATE = "a_late_worker_is_no_surprise_while_others_take_reports"
ONLY = "only_calls_on_demand_that_leave_nobody_waiting_can_surprise"
SOON = "a_surprise_that_comes_soon_after_the_last_one_counts_more"
HARM = "a_surprise_ends_calls_on_demand_for_a_time_that_grows_with_its_harm"
BUSY = "a_busy_time_does_not_end_calls_in_advance_after_a_surprise"
REMEMBER = "workers_remember_a_slow_handler_that_a_resting_worker_has_noticed"
# file, [(old, new)], name of a test that must fail
CONTROLS = {
    "none": None,
    "ends-without-a-call": (POOL, [(WAKE, WAKE.replace("        self.call.notify_one();\n", ""))], END),
    "deferred-unmeasured": (POOL, [(BEHIND, BEHIND.replace("crew(true)", "crew(false)"))], DEFERRED),
    "late-count-needs-few": (PACE, [(ENOUGH, ENOUGH.replace("(time / COUNT_NANOS)", "(time / time)"))], BURST),
    "late-count-rounds-up": (PACE, [(ENOUGH, ENOUGH.replace("(time / COUNT_NANOS)", "((time + COUNT_NANOS - 1) / COUNT_NANOS)"))], BURST),
    "late-count-needs-many": (PACE, [(ENOUGH, ENOUGH.replace("(time / COUNT_NANOS)", "(time / (COUNT_NANOS / 2))"))], OVERLAPS),
    "late-count-ends-all": (PACE, [(FEW, FEW.replace("< enough", "< enough || time >= 2 * COUNT_NANOS"))], BURST),
    "earlier-report": (PACE, [(TAKEN, "        self.taken = now;\n")], LATEST),
    "first-report": (PACE, [(TAKEN, "        if self.taken == 0 { self.taken = now; }\n")], AWAY),
    "no-report": (PACE, [(TAKEN, "")], AWAY),
    "returns-the-rest": (PACE, [(RETURN, RETURN.replace("noticed.max(time)", "time"))], PART),
    "returns-the-whole": (PACE, [(RETURN, RETURN.replace("noticed.max(time)", "now - start"))], LATE),
    "returns-nothing-noticed": (PACE, [(LAST, LAST.replace("        noticed\n", "        noticed.min(0)\n"))], PART),
    "any-surprise": (PACE, [(NOTICED, NOTICED.replace("self.surprised >= start", "self.surprised >= start || self.surprised < start"))], PART),
    "own-surprise": (PACE, [(NOTICED, NOTICED.replace("self.surprised >= start", "self.surprised >= now"))], PART),
    "part-of-noticed": (PACE, [(NOTICED, NOTICED.replace("{ now.saturating_sub(start) }", "{ time }"))], PART),
    "unsurprised": (PACE, [(RETURN, RETURN.replace("            self.surprised = now;\n", ""))], PART),
    "one-more": (PACE, [(FEW, FEW.replace("< enough", "<= enough"))], OVERLAPS),
    "never-ends": (PACE, [(FEW, FEW.replace("{ self.on_demand_from = u64::MAX; }", "{}"))], OVERLAPS),
    "busy-again": (PACE, [(AGAIN, AGAIN.replace("else if self.on_demand_from == u64::MAX {", "else {"))], SOON),
    "busy-ends-advance": (PACE, [(AGAIN, AGAIN.replace("now.max(self.in_advance_until)", "now"))], BUSY),
    "advance-only": (PACE, [(AGAIN, AGAIN.replace("now.max(self.in_advance_until)", "self.in_advance_until"))], SOON),
    "always-counts": (PACE, [(DUE, DUE.replace("now < self.next_count", "now < self.next_count && now == 0"))], OVERLAPS),
    "counts-longer": (PACE, [(DUE, DUE.replace("now < self.next_count", "now <= self.next_count"))], OVERLAPS),
    "keeps-count": (PACE, [(RESET, RESET.replace("        self.overlaps = 0;\n", ""))], OVERLAPS),
    "never-counted": (PACE, [(NEXT, "")], OVERLAPS),
    "late-count": (PACE, [(RESET, RESET.replace("share_work(time)", "share_work(COUNT_NANOS)"))], SHARE),
    "no-count": (PACE, [(RESET, RESET.replace("share_work(time)", "share_work(0)"))], SHARE),
    "whole-time": (PACE, [(WAITED, WAITED.replace("start.max(self.taken)", "start"))], LATE),
    "since-report": (PACE, [(WAITED, WAITED.replace("start.max(self.taken)", "self.taken"))], LATE),
    "watched": (PACE, [(IF, IF.replace("is_unwatched && ", "(is_unwatched || !is_unwatched) && "))], ONLY),
    "in-advance": (PACE, [(IF, IF.replace("self.is_on_demand(now) && ", ""))], ONLY),
    "any-time": (PACE, [(IF, IF.replace(" && is_slow(time)", ""))], LATE),
    "never-soon": (PACE, [(FACTOR, FACTOR.replace("{ SOON_FACTOR }", "{ 1 }"))], SOON),
    "always-soon": (PACE, [(FACTOR, FACTOR.replace("{ 1 }", "{ SOON_FACTOR }"))], HARM),
    "soon-too-long": (PACE, [(FACTOR, FACTOR.replace("< self.advance", "<= self.advance"))], SOON),
    "unknown-report": (PACE, [(LOOK, LOOK.replace("self.taken != 0 && ", ""))], AWAY),
    "late-unnoticed": (PACE, [(SEEN, "")], PART),
    "late-forgotten": (PACE, [(SEEN, ""), (AWAYS, AWAYS + "            self.surprised = 0;\n")], REMEMBER),
}

if __name__ == "__main__":
    name, *result = sys.argv[1:]
    if name == "names":
        print(*CONTROLS)
        raise SystemExit
    control = CONTROLS[name]
    if not result:
        if control:
            path, changes, _ = control
            text = path.read_text()
            for old, new in changes:
                if text.count(old) != 1:
                    raise SystemExit(f"{name}: {text.count(old)} matches of {old!r}")
                if old == new:
                    raise SystemExit(f"{name}: changes nothing")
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

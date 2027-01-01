"""Break the rule that chooses how many workers go on, or the one for slow handlers, then check that a test rejects it."""
import sys
from pathlib import Path

PACE = Path("src/pool/pace.rt")
GROW = "        if busy > share(FULL_PERCENT, workers) { self.regulars = (self.regulars + 1).min(self.cpus); }\n        else if"
SHRINK = "busy < share(SPARE_PERCENT, workers - 1) {\n            self.regulars = (self.regulars - 1).max(fewest_regulars(self.cpus));\n        }\n"
FEWEST = "fn fewest_regulars(cpus: usize) -> usize { cpus.saturating_sub(1).max(1) }\n"
FIRST = "regulars: fewest_regulars(cpus),"
TAKE = "        let (busy, workers) = (mem::take(&mut self.busy), self.regulars as u64);\n"
COUNT = "        self.share_work((now - self.next_count).saturating_add(COUNT_NANOS));\n"
ADD = "        self.busy = self.busy.saturating_add(mem::take(&mut worker.worked));\n"
PLACES = "        if self.is_on_demand(worker.now) { self.regulars } else { WATCHERS }\n"
WORKED = "        self.worked = self.done.saturating_sub(self.began);\n"
BEGIN = "        self.began = self.now;\n        self.worked = 0;\n"
NOTICED = "        let is_noticed = self.noticed >= start;\n"
TIME = "        let time = now.saturating_sub(if is_noticed { start } else { start.max(self.taken) });\n"
GUARD = "        if !is_noticed && !(is_unwatched && is_on_demand && is_slow(time)) { return 0; }\n"
SEEN = "        self.noticed = now;\n        // If the workers"
FACTOR = "        if is_on_demand { self.factor = if now - self.on_demand_from < self.advance { SOON_FACTOR } else { 1 }; }\n"
ADVANCE = "        let advance = harm(time).saturating_mul(ADVANCE_NANOS * self.factor).min(MAX_ADVANCE_NANOS);\n"
LONGER = "        if until > self.in_advance_until {\n"
LASTS = "            self.advance = advance;\n"
UNTIL = "            self.in_advance_until = until;\n"
BEGINS = "            if self.on_demand_from != u64::MAX { self.on_demand_from = until; }\n"
ENOUGH = "        if worker.only_looks && self.active >= self.cpus { return false; }\n"
MISSED = "        if is_unwatched { self.noticed = now; }\n"
PART, WHOLE = "a_slow_request_has_a_part_in_every_surprise_since_its_start", "a_slow_request_counts_as_a_whole_if_a_resting_worker_had_to_look_for_reports"
PROLONGS, FEW = "a_slow_request_prolongs_calls_in_advance_but_never_shortens_them", "a_slow_request_delays_calls_on_demand_also_while_few_reports_come_during_a_step"
SOON, ONLY = "a_surprise_that_comes_soon_after_the_last_one_counts_more", "only_calls_on_demand_that_leave_nobody_waiting_can_surprise"
LATE, HARM = "a_late_worker_is_no_surprise_while_others_take_reports", "a_surprise_ends_calls_on_demand_for_a_time_that_grows_with_its_harm"
RULE, CALLS = "as_many_workers_go_on_as_the_load_needs", "workers_call_on_demand_only_with_many_overlaps"
# On which CPUs the tests of a control run.
CPUS = {}
# file, [(old, new)], name of a test that must fail
CONTROLS = {
    "none": None,
    "never-helps": (PACE, [(GROW, GROW.replace("(self.regulars + 1).min(self.cpus)", "self.regulars.min(self.cpus)"))], RULE),
    "helps-early": (PACE, [(GROW, GROW.replace("busy > ", "busy >= "))], RULE),
    "helps-too-many": (PACE, [(GROW, GROW.replace(".min(self.cpus)", ".min(MAX_CPUS)"))], RULE),
    "one-share-for-all": (PACE, [(GROW, GROW.replace("workers)", "workers.min(1))"))], RULE),
    "never-rests": (PACE, [(SHRINK, SHRINK.replace("(self.regulars - 1)", "self.regulars"))], RULE),
    "rests-early": (PACE, [(SHRINK, SHRINK.replace("busy < ", "busy <= "))], RULE),
    "rests-too-many": (PACE, [(SHRINK, SHRINK.replace("fewest_regulars(self.cpus)", "1"))], RULE),
    "starts-with-one": (PACE, [(FIRST, "regulars: 1,")], RULE),
    "fewest-is-one": (PACE, [(FEWEST, FEWEST.replace("cpus.saturating_sub(1).max(1)", "cpus.min(1)"))], RULE),
    "fewest-is-two": (PACE, [(FEWEST, FEWEST.replace("cpus.saturating_sub(1).max(1)", "cpus.min(2)"))], RULE),
    "fewest-is-all": (PACE, [(FEWEST, FEWEST.replace("cpus.saturating_sub(1).max(1)", "cpus"))], RULE),
    "keeps-the-sum": (PACE, [(TAKE, TAKE.replace("mem::take(&mut self.busy)", "self.busy"))], RULE),
    "late-count": (PACE, [(COUNT, COUNT.replace("(now - self.next_count).saturating_add(COUNT_NANOS)", "COUNT_NANOS"))], RULE),
    "no-count": (PACE, [(COUNT, "        self.share_work(0);\n")], RULE),
    "counts-twice": (PACE, [(ADD, ADD.replace("mem::take(&mut worker.worked)", "worker.worked"))], RULE),
    "counts-nothing": (PACE, [(ADD, ADD.replace("mem::take(&mut worker.worked)", "mem::take(&mut worker.worked).min(0)"))], RULE),
    "counts-the-start": (PACE, [(BEGIN, BEGIN.replace("        self.worked = 0;\n", ""))], RULE),
    "counts-one-moment": (PACE, [(WORKED, WORKED.replace("self.began)", "self.done)"))], RULE),
    "always-one": (PACE, [(PLACES, PLACES.replace("self.regulars", "self.regulars.min(1)"))], RULE),
    "all-cpus": (PACE, [(PLACES, PLACES.replace("self.regulars", "self.regulars.max(self.cpus)"))], RULE),
    "one-in-advance": (PACE, [(PLACES, PLACES.replace("WATCHERS", "self.regulars"))], CALLS),
    "noticed-later": (PACE, [(NOTICED, NOTICED.replace(">=", ">"))], PART),
    "noticed-by-nobody": (PACE, [(NOTICED, NOTICED.replace(">= start", ">= start.max(u64::MAX)"))], PART),
    "part-of-noticed": (PACE, [(TIME, TIME.replace("{ start } else", "{ start.max(self.taken) } else"))], WHOLE),
    "always-whole": (PACE, [(TIME, TIME.replace("{ start.max(self.taken) }", "{ start }"))], LATE),
    "watched-surprise": (PACE, [(GUARD, GUARD.replace("is_unwatched && ", ""))], ONLY),
    "surprise-in-advance": (PACE, [(GUARD, GUARD.replace(" && is_on_demand", ""))], ONLY),
    "fast-surprise": (PACE, [(GUARD, GUARD.replace(" && is_slow(time)", ""))], LATE),
    "surprise-unseen": (PACE, [(SEEN, SEEN.replace("self.noticed = now;", "self.noticed = self.noticed.max(0);"))], PART),
    "always-new-factor": (PACE, [(FACTOR, FACTOR.replace("if is_on_demand { ", "{ ").replace("now - self.on_demand_from", "now.saturating_sub(self.on_demand_from)"))], PROLONGS),
    "never-soon": (PACE, [(FACTOR, FACTOR.replace("{ SOON_FACTOR }", "{ SOON_FACTOR.min(1) }"))], SOON),
    "always-soon": (PACE, [(FACTOR, FACTOR.replace("{ 1 }", "{ SOON_FACTOR }"))], HARM),
    "soon-for-longer": (PACE, [(FACTOR, FACTOR.replace(" < self.advance", " <= self.advance"))], SOON),
    "no-factor": (PACE, [(ADVANCE, ADVANCE.replace(" * self.factor", ""))], SOON),
    "no-limit": (PACE, [(ADVANCE, ADVANCE.replace(".min(MAX_ADVANCE_NANOS)", ".max(MAX_ADVANCE_NANOS.min(1))"))], HARM),
    "shortens": (PACE, [(LONGER, LONGER.replace("until > self.in_advance_until", "until > 0"))], PROLONGS),
    "never-prolongs": (PACE, [(LONGER, LONGER.replace("until > self.in_advance_until", "now >= self.in_advance_until"))], PART),
    "forgets-how-long": (PACE, [(LASTS, LASTS.replace("= advance", "= advance.min(0)"))], SOON),
    "forgets-until-when": (PACE, [(UNTIL, UNTIL.replace("= until", "= until.min(0)"))], FEW),
    "begins-without-many": (PACE, [(BEGINS, "            self.on_demand_from = until;\n")], FEW),
    "goes-on": (PACE, [(BEGINS, "")], HARM),
    "looks-beside-enough": (PACE, [(ENOUGH, ENOUGH.replace("self.active >= self.cpus", "self.active > self.cpus"))], WHOLE),
    "rests-in-advance-too": (PACE, [(ENOUGH, ENOUGH.replace("worker.only_looks && ", ""))], WHOLE),
    "notices-beside-others": (PACE, [(MISSED, MISSED.replace("if is_unwatched ", ""))], WHOLE),
    "notices-nothing": (PACE, [(MISSED, MISSED.replace("if is_unwatched ", "if is_unwatched && now == 0 "))], WHOLE),
    "notices-in-advance": (PACE, [(MISSED, MISSED.replace("if is_unwatched ", "if is_unwatched && !worker.only_looks "))], WHOLE),
}

if __name__ == "__main__":
    name, *result = sys.argv[1:]
    if name == "names":
        print(*CONTROLS)
        raise SystemExit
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

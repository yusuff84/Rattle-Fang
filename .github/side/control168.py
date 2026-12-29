"""Break one rule of calls on demand, then check that a test rejects it."""
import sys
from pathlib import Path

PACE, POOL, SERVER, LIB = Path("src/pool/pace.rt"), Path("src/pool.rt"), Path("src/server.rt"), Path("src/lib.rt")
READINESS = Path("src/readiness.rt")
# Tests of the rules.
FEW, RULES, SOMEBODY = "only_several_workers_on_few_cpus_call", "workers_call_on_demand_only", "a_worker_calls_another_only_if_somebody"
CLOSED, OVERLAPS, ONE = "workers_without_a_pace", "only_reports_that_come_during_a_step", "one_resting_worker_looks"
FREE = "a_resting_worker_looks_for_reports_only_if"
HARM, QUIET, PART = "a_surprise_ends_calls_on_demand", "only_calls_on_demand_that_leave_nobody", "a_slow_request_has_a_part"
HELPED, AT_ONCE, HELPS = "a_worker_calls_another_if_many_reports_wait", "a_worker_that_has_been_called_counts", "a_worker_calls_another_one_while_many"
LATE_ONE, MEASURES = "a_late_worker_is_no_surprise", "workers_measure_every_handler_at_first"
SOON, AWAY = "a_surprise_that_comes_soon", "workers_call_in_advance_after_nobody"
KEEPS_ON, ORDER = "a_busy_time_does_not_end", "every_report_that_has_left_the_kernel"
MANY, AGAIN = "a_worker_takes_many_reports_at_once_only_if", "a_worker_that_finds_no_report"
HABIT, KIND, LIMIT = "a_kind_of_request_may_be_slow", "the_kind_of_a_request_depends", "only_a_handler_that_takes_ten"
# Tests of the pool.
TAKE_OVER, BESIDE, CALLED = "resting_workers_take_over", "a_resting_worker_takes_reports_from_a_late_one", "a_worker_that_looks_for_reports_now_and_then"
WANTED = "a_worker_waits_for_reports_if_nobody_could_call_it"
NOTICED, END, WIRED = "workers_remember_a_slow_handler", "resting_workers_end_with_the_pool", "only_several_workers_of_a_server"
CODE, CLIENT = "another_worker_serves_requests_while_one_runs", "another_worker_serves_requests_while_one_waits"
REST, NOBODY, SAVE = "only_requests_that_may_be_slow", "a_worker_calls_another_before_slow_work", "a_call_before_slow_work_is_no_call"
SHARE, ANSWER = "workers_share_the_reports", "a_worker_that_is_called_finds"
EMPTY, TOGETHER = "a_busy_worker_leaves_no_report", "reports_that_leave_the_kernel_together"
BEGINS, GONE = "a_step_begins_with_a_report", "reports_that_have_left_the_kernel_do_not_outlive"
GONE_ON, DURING, EXPECT = "connections_that_arrive_during_a_step", "reports_that_come_during_a_step", "workers_expect_slow_requests_after"
LONG = "a_long_request_needs_one_call"
UNKNOWN, TIME = "requests_of_an_unknown_kind", "only_the_time_of_the_handler"
AFTER_LONG = "a_worker_measures_the_handlers_after_a_long_step"
ORDERS, BESIDES = "no_order_of_requests_hides", "a_worker_measures_no_handler_if_enough"
CALL_TIME, START = "the_time_of_a_handler_starts_after", "the_time_before_the_start_of_a_worker"
RESTED, REPORTED = "a_worker_that_has_rested_for_a_while", "a_step_begins_when_a_report_comes"
TIRES, YIELDS = "a_worker_that_saves_breaks_needs_one_after", "a_worker_lets_others_run_only_if"
SAVING, LONG_BREAK, FREELY = "workers_save_breaks_with_many_overlaps", "a_break_is_long_if_another", "a_worker_that_saves_no_breaks_needs_one"
STAYS = "workers_save_breaks_for_longer_if_the_other"
TELLS, STEPS = "a_long_break_of_one_worker_makes", "only_a_worker_that_saves_breaks_works_on"
LONGER, LISTS = "a_worker_that_saves_breaks_works_for_longer_if", "the_cpus_in_a_list_of_linux"
TURNS, LOOKS_LATER = "the_turn_of_a_worker_begins_again", "a_worker_does_not_look_for_new_connections"
LOOKS_FIRST = "a_worker_looks_for_new_connections_before"
# What the mistakes change.
BUSY = "        let since = nanos(start, self.epoch).max(self.resumed);\n"
TIRED = "        if self.saves_breaks { return is_over && now.saturating_sub(self.resumed) >= self.work_nanos; }\n"
DUE = "        if now.saturating_sub(self.asked) < 1_000 * TURN_MICROS { return false; }\n"
SAVES = "        worker.saves_breaks = self.on_demand_from != u64::MAX || now < self.saves_breaks_until;\n"
IS_SOON = "            let is_soon = now - self.saves_breaks_until < self.saving;\n"
AGAIN_LONG = "        if now >= self.saves_breaks_until {\n"
TWICE = "(2 * self.saving).min(MAX_SAVING_NANOS)"
ENDED = "        if worker.end_break(start, now) { self.save_breaks(now); }\n"
ALLOWED = "let has_break = worker.needs_break(is_over, now) && self.is_crowded(spare);"
GOES_ON = "        if !is_over && !has_break { return now; }\n"
BEGINS_TURN = "        *start = now;\n"
LOOK = "        let mut now = now.map(|now| self.end_turn(now, turn));\n"
OWN_LONG = "        self.saves_breaks |= is_long;\n"
PAUSED = "        if self.began.saturating_sub(self.done) >= PAUSE_NANOS { self.resumed = self.began; }\n"
FEW_CPUS = "if cpus > MAX_CPUS || workers < 2 { return None; }"
OVERLAP = "if has_no_rest || watchers == 0 && !is_on_demand {"
ACTIVE = """        if worker.round == Some(self.round) { return; }
        worker.round = Some(self.round);
        self.active += 1;
"""
HELP = "if watchers == 0 && self.active < self.cpus && self.ready.count() >= MANY_WAITING { return Need::Watcher; }"
RESTS = "if mem::take(&mut worker.round) == Some(self.round) { self.active = self.active.saturating_sub(1); }"
PATROL = "self.patrol = if is_on_demand { Patrol::Resting } else { Patrol::Nobody };"
UNWATCHED = "if is_unwatched && self.taken != 0 && now.saturating_sub(self.taken) >= AWAY_NANOS {\n            self.surprise(self.taken, now, true);\n"
LATE = "if !worker.only_looks && is_unwatched { self.surprised = now; }"
LOOKS = "        !worker.only_looks || self.active < self.cpus\n"
SURPRISE = "if is_unwatched && self.is_on_demand(now) && is_slow(time) {"
COUNTED = "let time = now.saturating_sub(start.max(self.taken));"
SINCE = "        if self.surprised >= start { now.saturating_sub(start) } else { 0 }\n"
REMEMBERS = "habits.remember(run.kind, self.surprise(run.start, now))"
FACTOR = "if now - self.on_demand_from < self.advance { SOON_FACTOR } else { 1 }"
LASTED = "self.on_demand_from = now.max(self.in_advance_until);"
ALONE = "{ self.watchers == 0 && self.resting != 0 }"
COVER = "        self.cover();\n"
READ = "|| { cover(crew); may_dispatch() }"
CLOSE = "        self.watch.lock().unwrap().pace = None;\n"
PLACES = "if self.is_on_demand(worker.now) { 1 } else { WATCHERS }"
COUNTS = "if now < self.next_count { return; }"
FILLS = "worker.streak >= LONG_STREAK && watchers == 0 && self.is_on_demand(worker.now);"
FOUND = "if worker.only_looks() { self.hand_over(self.watch.lock().unwrap(), worker); } else { worker.begin(); }"
FAST = "            (false, true) => habits.forget(run.kind),\n"
WARY, SAMPLE = "now - self.on_demand_from < WARY_NANOS", "self.lot >> (64 - SAMPLE_BITS) == 0"
IS_LONG = "self.was_long = self.done.saturating_sub(self.began) >= LONG_NANOS * (1 + u64::from(self.more));"
DRAWS = "self.lot = mix(self.lot, 0).wrapping_add(1);"
BEGIN = "if is_covered { self.cover(); } else if !self.is_timed { return None; }"
TIMED, STARTS = "{ pool.crew(self.is_timed) }", "        worker.finish(start);\n        worker.begin();\n"
# With more CPUs than that the workers never call on demand, so these two mistakes change nothing there.
CPUS = {"never-allowed": "0,1", "allowed-wakeable": "0,1"}
# file, [(old, new)], name of a test that must fail
CONTROLS = {
    "none": None,
    "every-cpu": (PACE, [(FEW_CPUS, "if cpus > MAX_CPUS * 1_000 || workers < 2 { return None; }")], FEW),
    "one-worker": (PACE, [(FEW_CPUS, "if cpus > MAX_CPUS { return None; }")], FEW),
    "fewer-cpus": (PACE, [(FEW_CPUS, "if cpus >= MAX_CPUS || workers < 2 { return None; }")], FEW),
    "always-busy": (PACE, [("{ now >= self.on_demand_from }", "{ now >= self.on_demand_from || self.cpus != 0 }")], RULES),
    "no-advance": (PACE, [("            self.on_demand_from = self.in_advance_until;\n", "            self.on_demand_from = now;\n")], HARM),
    "busy-ends-advance": (PACE, [(LASTED, "self.on_demand_from = now;")], KEEPS_ON),
    "counts-late": (PACE, [("        self.count(now);\n        self.taken = now;\n", "        self.taken = now;\n")], RULES),
    "never-taken": (PACE, [("        self.taken = now;\n", "")], AWAY),
    "first-taken": (PACE, [("        self.taken = now;\n", "        if self.taken == 0 { self.taken = now; }\n")], AWAY),
    "every-report": (PACE, [(OVERLAP, "if has_no_rest || watchers == 0 && !is_on_demand || self.cpus != 0 {")], OVERLAPS),
    "only-calls": (PACE, [(OVERLAP, "if watchers == 0 && !is_on_demand && (has_no_rest || !has_no_rest) {")], OVERLAPS),
    "only-at-once": (PACE, [(OVERLAP, "if has_no_rest {")], OVERLAPS),
    "calls-on-demand": (PACE, [(OVERLAP, "if has_no_rest || watchers == 0 {")], OVERLAPS),
    "whole-step": (PACE, [(".saturating_mul(2) < self.done", " < self.done")], OVERLAPS),
    "calls-nobody": (PACE, [("        if resting == 0 { return Need::Nothing; }\n", "        let _ = resting;\n")], SOMEBODY),
    "never-in-advance": (PACE, [("        if !is_on_demand { return in_advance(watchers); }\n", "")], RULES),
    "patrols-again": (PACE, [("        if self.patrol != Patrol::Nobody { return Need::Nothing; }\n", "")], RULES),
    "forgets-patrol": (PACE, [("        self.patrol = Patrol::Called;\n", "")], RULES),
    "cover-counts": (PACE, [("self.overlaps.saturating_sub(1)", "self.overlaps.saturating_sub(0)")], RULES),
    "cover-wraps": (PACE, [("self.overlaps.saturating_sub(1)", "self.overlaps.wrapping_sub(1)")], RULES),
    "cover-forgets": (PACE, [("        self.is_wanted = is_unwatched;\n", "        let _ = is_unwatched;\n")], WANTED),
    "always-wanted": (PACE, [("        self.is_wanted = is_unwatched;\n", "        self.is_wanted = is_unwatched || !is_unwatched;\n")], WANTED),
    "still-wanted": (PACE, [("let is_wanted = mem::take(&mut self.is_wanted);", "let is_wanted = self.is_wanted;")], WANTED),
    "always-counts": (PACE, [(COUNTS, "if now < self.next_count && now == 0 { return; }")], RULES),
    "counts-longer": (PACE, [(COUNTS, COUNTS.replace("<", "<="))], RULES),
    "one-more": (PACE, [("if self.overlaps < many_overlaps(self.cpus) {", "if self.overlaps <= many_overlaps(self.cpus) {")], RULES),
    "one-cpu-like-others": (PACE, [("if cpus == 1 { MANY_ON_ONE_CPU }", "if cpus == 0 { MANY_ON_ONE_CPU }")], RULES),
    "others-like-one-cpu": (PACE, [("if cpus == 1 { MANY_ON_ONE_CPU }", "if cpus != 0 { MANY_ON_ONE_CPU }")], RULES),
    "two-like-one-cpu": (PACE, [("if cpus == 1 { MANY_ON_ONE_CPU }", "if cpus <= 2 { MANY_ON_ONE_CPU }")], RULES),
    "three-like-two": (PACE, [("(COUNT_NANOS / look_nanos(cpus))", "(COUNT_NANOS / look_nanos(2))")], RULES),
    "as-for-one": (PACE, [("(COUNT_NANOS / look_nanos(cpus))", "(COUNT_NANOS / LOOK_NANOS)")], RULES),
    "never-ends": (PACE, [("if self.overlaps < many_overlaps(self.cpus) { self.on_demand_from = u64::MAX; }", "if self.overlaps < many_overlaps(self.cpus) {}")], RULES),
    "busy-again": (PACE, [("else if self.on_demand_from == u64::MAX { ", "else { ")], SOON),
    "keeps-count": (PACE, [("        self.overlaps = 0;\n", "")], RULES),
    "never-counted": (PACE, [("        self.next_count = now.saturating_add(COUNT_NANOS);\n", "")], RULES),
    "looks-and-waits": (PACE, [("        if worker.only_looks { return if is_wanted { 1 } else { 0 }; }\n", "        let _ = is_wanted;\n")], FREE),
    "active-again": (PACE, [(ACTIVE, "        self.active += 1;\n")], FREE),
    "never-active": (PACE, [(ACTIVE, "        let _ = worker;\n")], FREE),
    "goes-uncounted": (PACE, [("        self.overlaps = self.overlaps.saturating_add(worker.more);\n", "")], OVERLAPS),
    "goes-twice": (PACE, [("        worker.more = 0;\n", "")], OVERLAPS),
    "one-place": (PACE, [(PLACES, PLACES.replace("WATCHERS", "1"))], RULES),
    "two-places": (PACE, [(PLACES, PLACES.replace("{ 1 }", "{ WATCHERS }"))], RULES),
    "only-looks-on": (PACE, [("Rest {\n        worker.only_looks = false;\n", "Rest {\n")], FREE),
    "all-patrol": (PACE, [("        if self.patrol == Patrol::Resting { return Rest::UntilCall; }\n", "")], ONE),
    "patrol-unseen": (PACE, [(PATROL, "self.patrol = if is_on_demand { Patrol::Called } else { Patrol::Nobody };")], ONE),
    "patrol-pending": (PACE, [(PATROL, "if is_on_demand { self.patrol = Patrol::Resting; }")], ONE),
    "sleeps-unwatched": (PACE, [("        if !is_on_demand { return rest_in_advance(watchers); }\n", "        if !is_on_demand { return rest_in_advance(watchers.max(1)); }\n")], ONE),
    "one-round": (PACE, [("        self.round = self.round.wrapping_add(1);\n", "")], FREE),
    "active-stays": (PACE, [("        self.active = 0;\n", "")], FREE),
    "same-time": (PACE, [("Duration::from_nanos(look_nanos(self.cpus))", "Duration::from_nanos(look_nanos(1))")], ONE),
    "patrol-stays": (PACE, [("bool {\n        self.patrol = Patrol::Nobody;\n", "bool {\n")], ONE),
    "old-step": (PACE, [("        worker.began = worker.done;\n", "")], OVERLAPS),
    "no-clock": (PACE, [("if now == 0 { return true; }", "if now == 0 { return false; }")], FREE),
    "look-uncounted": (PACE, [("        self.count(now);\n        " + UNWATCHED, "        " + UNWATCHED)], FREE),
    "watched-away": (PACE, [(UNWATCHED, UNWATCHED.replace("is_unwatched", "(is_unwatched || !is_unwatched)"))], AWAY),
    "no-away": (PACE, [(UNWATCHED, UNWATCHED.replace("AWAY_NANOS", "AWAY_NANOS * 1_000_000"))], AWAY),
    "every-away": (PACE, [(UNWATCHED, UNWATCHED.replace("AWAY_NANOS", "AWAY_NANOS - 1_000"))], AWAY),
    "short-away": (PACE, [(UNWATCHED, UNWATCHED.replace("self.surprise(self.taken,", "self.surprise(now,"))], AWAY),
    "unknown-away": (PACE, [(UNWATCHED, UNWATCHED.replace("self.taken != 0 && ", ""))], AWAY),
    "joins-on-demand": (PACE, [("worker.only_looks = self.is_on_demand(now);", "worker.only_looks = self.is_on_demand(now) && self.cpus == 0;")], FREE),
    "late-unnoticed": (PACE, [("        " + LATE + "\n", "")], PART),
    "late-watched": (PACE, [(LATE, LATE.replace(" && is_unwatched", ""))], PART),
    "late-on-demand": (PACE, [(LATE, LATE.replace("!worker.only_looks && ", ""))], PART),
    "looks-always": (PACE, [(LOOKS, "        !worker.only_looks || self.active < self.cpus || self.cpus != 0\n")], FREE),
    "looks-never": (PACE, [(LOOKS, "        !worker.only_looks\n")], FREE),
    "looks-crowded": (PACE, [(LOOKS, "        !worker.only_looks || self.active <= self.cpus\n")], FREE),
    "rests-in-advance": (PACE, [(LOOKS, "        self.active < self.cpus\n")], AWAY),
    "watched": (PACE, [(SURPRISE, "if (is_unwatched || !is_unwatched) && self.is_on_demand(now) && is_slow(time) {")], QUIET),
    "in-advance": (PACE, [(SURPRISE, "if is_unwatched && is_slow(time) {")], QUIET),
    "advance-only": (PACE, [(LASTED, "self.on_demand_from = self.in_advance_until;")], SOON),
    "never-soon": (PACE, [(FACTOR, FACTOR.replace("SOON_FACTOR", "1"))], SOON),
    "always-soon": (PACE, [(FACTOR, FACTOR.replace("{ 1 }", "{ SOON_FACTOR }"))], HARM),
    "soon-too-long": (PACE, [(FACTOR, FACTOR.replace("<", "<="))], SOON),
    "no-cap": (PACE, [(".min(MAX_ADVANCE_NANOS)", ".min(MAX_ADVANCE_NANOS * 1_000)")], HARM),
    "advance-overflows": (PACE, [("harm(time).saturating_mul(ADVANCE_NANOS * factor)", "(harm(time) * ADVANCE_NANOS * factor)")], HARM),
    "no-square": (PACE, [("    times.saturating_mul(times)\n", "    times\n")], HARM),
    "harm-wraps": (PACE, [("    times.saturating_mul(times)\n", "    times.wrapping_mul(times)\n")], HARM),
    "unsurprised": (PACE, [("            self.surprised = now;\n", "")], PART),
    "any-surprise": (PACE, [(SINCE, SINCE.replace(">= start", ">= start || self.surprised < start"))], PART),
    "own-surprise": (PACE, [(SINCE, SINCE.replace(">= start", ">= now"))], PART),
    "part-of-noticed": (PACE, [(SINCE, SINCE.replace("now.saturating_sub(start)", "time"))], PART),
    "whole-time": (PACE, [(COUNTED, "let time = now.saturating_sub(start);")], LATE_ONE),
    "since-report": (PACE, [(COUNTED, "let time = now.saturating_sub(self.taken);")], LATE_ONE),
    "any-time": (PACE, [(SURPRISE, SURPRISE.replace(" && is_slow(time)", ""))], LATE_ONE),
    "closed-places": (PACE, [("let Some(pace) = pace else { return WATCHERS };", "let Some(pace) = pace else { return 1 };")], CLOSED),
    "closed-takes": (PACE, [("            None => in_advance(watchers),\n", "            None => Need::Nothing,\n")], CLOSED),
    "closed-rests": (PACE, [("let Some(pace) = pace else { return rest_in_advance(watchers) };", "let Some(pace) = pace else { return Rest::UntilCall };")], CLOSED),
    "closed-looks": (PACE, [("let Some(pace) = pace else { return true };", "let Some(pace) = pace else { return false };")], CLOSED),
    "calls-twice": (PACE, [("Need { if watchers == 0 { Need::Watcher } else { Need::Nothing } }", "Need { if watchers < WATCHERS { Need::Watcher } else { Need::Nothing } }")], CLOSED),
    "still-only-looks": (PACE, [("{ self.resumed = self.began; }\n        self.only_looks = false;\n", "{ self.resumed = self.began; }\n")], FREE),
    "known": (PACE, [("AtomicU16::new(1)", "AtomicU16::new(0 * 1)")], HABIT),
    "never-forgets": (PACE, [("if left != 0 { let _ =", "if left != 0 && left == 0 { let _ =")], HABIT),
    "forgets-all": (PACE, [("compare_exchange(left, left - 1,", "compare_exchange(left, 0,")], HABIT),
    "count-wraps": (PACE, [("harm(nanos).min(u64::from(u16::MAX)) as u16", "harm(nanos) as u16")], HABIT),
    "count-shrinks": (PACE, [("times.max(count.load(Ordering::Relaxed))", "times")], HABIT),
    "one-kind": (PACE, [("(hash >> (64 - KIND_BITS)) as usize", "((hash >> (64 - KIND_BITS)) as usize).min(0)")], KIND),
    "any-method": (PACE, [("for bytes in [rest, method] {", "let _ = method;\n        for bytes in [rest] {")], KIND),
    "any-end": (PACE, [("for bytes in [rest, method] {", "let _ = rest;\n        for bytes in [method] {")], KIND),
    "any-start": (PACE, [("for &word in words { hash = mix(hash, u64::from_le_bytes(word)); }", "let _ = words;")], KIND),
    "over-limit": (PACE, [("{ nanos >= SLOW_NANOS }", "{ nanos > SLOW_NANOS }")], LIMIT),
    "no-crew": (POOL, [("        let habits = self.habits.as_ref()?;\n", "        if self.habits.is_some() { return None; }\n        let habits = self.habits.as_ref()?;\n")], CODE),
    "no-pool-crew": (POOL, [("{ if self.habits.is_some() { self.call_cover(true); } }", "{ if self.habits.is_none() { self.call_cover(true); } }")], CODE),
    "free-cover": (POOL, [("{ if self.habits.is_some() { self.call_cover(true); } }", "{ if self.habits.is_some() { self.call_cover(false); } }")], SAVE),
    "each-read": (PACE, [("        if is_first { self.overlaps = self.overlaps.saturating_sub(1); }\n", "        let _ = is_first;\n        self.overlaps = self.overlaps.saturating_sub(1);\n")], LONG),
    "forgets-cover": (POOL, [("!self.has_covered.replace(true)", "!self.has_covered.replace(false)")], LONG),
    "every-crew": (POOL, [("self.habits = pace.as_ref().map(|_| Habits::new());", "self.habits = Some(Habits::new());")], UNKNOWN),
    "wrong-loop": (POOL, [("            Some(mut worker) => self.work_as(&mut worker, spare),\n", "            Some(_) => self.work_as(&mut InAdvance, spare),\n")], TAKE_OVER),
    "never-finishes": (POOL, [("            worker.finish(now);\n", "            let _ = now;\n")], EMPTY),
    "first-goes-on": (POOL, [("                None => input.seen = now,\n", "                None => { worker.go_on(); input.seen = now; }\n")], GONE_ON),
    "not-going-on": (POOL, [("                Some(_) => worker.go_on(),\n", "                Some(_) => (),\n")], GONE_ON),
    "no-hand-over": (POOL, [(FOUND, "let _ = worker.only_looks();\n                worker.begin();")], TAKE_OVER),
    "found-without-begin": (POOL, [(FOUND, FOUND.replace(" else { worker.begin(); }", ""))], BEGINS),
    "waited-without-begin": (POOL, [("{ self.call.notify_one(); }\n        worker.begin();\n", "{ self.call.notify_one(); }\n")], REPORTED),
    "never-wakes": (POOL, [("watch = self.call.wait_timeout(watch, time).unwrap().0;", "let _ = time;\n                    watch = self.call.wait(watch).unwrap();")], TAKE_OVER),
    "call-lost": (POOL, [("if has_to_look && watch.called == 0 {", "if has_to_look {")], CALLED),
    "still-resting": (POOL, [("                watch.resting -= 1;\n                return Ok(Duty::Look);\n", "                return Ok(Duty::Look);\n")], BESIDE),
    "patrol-not-woken": (PACE, [("            Need::Patrol => true,\n", "            Need::Patrol => false,\n")], TAKE_OVER),
    "patrol-watches": (PACE, [("            Need::Patrol => true,\n", "            Need::Patrol => watch.call(),\n")], TAKE_OVER),
    "covers-nobody": (POOL, [("let is_called = watch.is_unwatched() && watch.call();", "let is_called = watch.is_unwatched() && watch.resting == 0 && watch.call();")], CODE),
    "covers-again": (POOL, [("let is_called = watch.is_unwatched() && watch.call();", "let is_called = watch.call();")], NOBODY),
    "cover-saves": (POOL, [("        if let Some(pace) = &mut watch.pace { pace.cover(is_first, is_unwatched); }\n", "        let _ = (is_first, is_unwatched);\n")], SAVE),
    "begin-alone": (POOL, [(BEGIN, "if !is_covered && !self.is_timed { return None; }")], CODE),
    "always-timed": (POOL, [(BEGIN, "if is_covered { self.cover(); }")], UNKNOWN),
    "never-learns": (POOL, [("{ self.pool.learn(run, now); }", "{ let _ = (run, now); }")], TIME),
    "covers-every": (POOL, [("let is_covered = self.habits.may_be_slow(kind);", "let is_covered = self.habits.may_be_slow(kind) || kind < usize::MAX;")], REST),
    "surprise-watched": (POOL, [(ALONE, "{ self.resting != 0 }")], EXPECT),
    "surprise-alone": (POOL, [(ALONE, "{ self.watchers == 0 }")], EXPECT),
    "begin-early": (POOL, [("        " + BEGIN, "        let early = Instant::try_now().ok()?;\n        " + BEGIN), ("start: Instant::try_now().ok()?, is_covered })", "start: early, is_covered })")], CALL_TIME),
    "always-slow": (POOL, [(FAST, "")], UNKNOWN),
    "slow-once": (POOL, [(FAST, FAST.replace("(false, true)", "(_, true)"))], UNKNOWN),
    "no-memory": (POOL, [(REMEMBERS, "{ let _ = self.surprise(run.start, now); }")], EXPECT),
    "always-remembers": (POOL, [(REMEMBERS, "{ self.surprise(run.start, now); habits.remember(run.kind, pace::nanos(now, run.start)) }")], EXPECT),
    "late-forgotten": (PACE, [("        " + LATE + "\n", ""), (UNWATCHED, UNWATCHED + "            self.surprised = 0;\n")], NOTICED),
    "no-cover-cancel": (POOL, [("    fn cancel(&self, lease: Lease) {\n" + COVER, "    fn cancel(&self, lease: Lease) {\n")], CODE),
    "no-cover-suspend": (POOL, [("belongs to the application.\n" + COVER, "belongs to the application.\n")], CODE),
    "release-suspend": (POOL, [("let Some(token) = identity::pack(lease.index, turn, false) else { return self.cancel(lease); };", "let Some(token) = identity::pack(lease.index, turn, false) else { return self.release(lease); };")], CODE),
    "no-cover-resume": (POOL, [("    fn resume_deferred(&self, mut lease: Lease, input: &mut Input) {\n" + COVER, "    fn resume_deferred(&self, mut lease: Lease, input: &mut Input) {\n")], CODE),
    "no-cover-upgrade": (POOL, [("head: Vec<u8>, handler: EventHandler) {\n" + COVER, "head: Vec<u8>, handler: EventHandler) {\n")], CODE),
    "no-cover-socket": (POOL, [("    fn serve_websocket(&self, mut lease: Lease, input: &mut Input) {\n" + COVER, "    fn serve_websocket(&self, mut lease: Lease, input: &mut Input) {\n")], CODE),
    "no-close": (POOL, [(CLOSE, "")], END),
    "no-cover-reader": (LIB, [("    // The route reads the body, so it waits for the client itself.\n    if limits.is_some() { cover(crew); }\n", "")], CODE),
    "no-cover-stream": (LIB, [("            // The producer belongs to the application.\n            cover(crew);\n", "")], CODE),
    "no-begin": (LIB, [("        Some(crew) if limits.is_none() => timed_wire(", "        Some(crew) if limits.is_none() && limits.is_some() => timed_wire(")], TIME),
    "no-end": (LIB, [("    if let Some(run) = run { crew.end(run); }\n", "    let _ = run;\n")], TIME),
    "no-cover-head": (LIB, [("        " + READ + ", websocket)?;\n", "        || may_dispatch(), websocket)?;\n")], CLIENT),
    "no-cover-body": (LIB, [("&mut held, " + READ + ",\n            &head,", "&mut held, || may_dispatch(),\n            &head,")], CLIENT),
    "no-cover-write": (LIB, [("    cover(crew);\n    let start = Instant::try_now().ok()?;\n", "    let _ = crew;\n    let start = Instant::try_now().ok()?;\n")], CLIENT),
    "no-cover-response": (LIB, [("matches!(next, Next::Request), config, crew)?;", "matches!(next, Next::Request), config, None)?;")], CLIENT),
    "no-cover-completion": (POOL, [("                            self.crew(true).as_ref()),\n", "                            None),\n")], CLIENT),
    "no-crew-behind": (POOL, [("        let crew = self.crew(true);\n        self.exchange(crew.as_ref(), lease, input, followup);\n", "        self.exchange(None, lease, input, followup);\n")], CLIENT),
    # A call for help.
    "no-help": (PACE, [("        " + HELP + "\n", "")], HELPS),
    "helps-late": (PACE, [(HELP, HELP.replace(">=", ">"))], HELPED),
    "helps-early": (PACE, [(HELP, HELP.replace("MANY_WAITING", "MANY_WAITING - 1"))], HELPED),
    "helps-crowded": (PACE, [(HELP, HELP.replace("<", "<="))], HELPED),
    "helps-watched": (PACE, [(HELP, HELP.replace("watchers == 0 && ", ""))], HELPED),
    "rests-active": (PACE, [("        " + RESTS + "\n", "")], HELPED),
    "rests-twice": (PACE, [(RESTS, RESTS.replace("mem::take(&mut worker.round)", "worker.round"))], HELPED),
    "helps-again": (PACE, [("        self.activate(worker);\n        self.count(now);\n", "        self.count(now);\n")], AT_ONCE),
    # Reports that have left the kernel.
    "fills-early": (PACE, [(FILLS, FILLS.replace("worker.streak >= LONG_STREAK && ", ""))], MANY),
    "fills-late": (PACE, [(FILLS, FILLS.replace(">=", ">"))], MANY),
    "fills-beside": (PACE, [(FILLS, FILLS.replace("watchers == 0", "(watchers == 0 || watchers != 0)"))], MANY),
    "fills-in-advance": (PACE, [(FILLS, FILLS.replace(" && self.is_on_demand(worker.now)", ""))], MANY),
    "lost-in-advance": (PACE, [("        let report = self.ready.take();\n        let takes_many", "        let report = if self.is_on_demand(worker.now) { self.ready.take() } else { None };\n        let takes_many")], MANY),
    "streak-for-ever": (PACE, [("{ worker.streak.saturating_add(1) } else { 0 };", "{ worker.streak.saturating_add(1) } else { worker.streak };")], MANY),
    "asks-again": (PACE, [("        if report.is_none() { worker.streak = 0; }\n", "")], AGAIN),
    "streak-through-rest": (PACE, [("        worker.streak = 0;\n        if mem::take", "        if mem::take")], AGAIN),
    "old-place": (PACE, [("        self.next = 0;\n", "")], ORDER),
    "one-less": (READINESS, [("{ *report = mark(decode(event)); }\n        Ok(count)\n", "{ *report = mark(decode(event)); }\n        Ok(count.saturating_sub(1))\n")], "the_oldest_reports_can_be_taken_together"),
    "called-in-vain": (PACE, [("        let report = pace.as_mut()?.ready.take()?;\n", "        let _ = pace;\n        let report: u64 = None?;\n")], ANSWER),
    # When the workers read the clock.
    "measures-in-advance": (PACE, [("worker.is_timed = is_on_demand\n            && (", "worker.is_timed = now != 0 || is_on_demand\n            && (")], MEASURES),
    "measures-all": (PACE, [(SAMPLE, SAMPLE.replace("== 0", "< 1 << SAMPLE_BITS"))], MEASURES),
    "measures-none": (PACE, [(SAMPLE, SAMPLE.replace("== 0", "== 1 << SAMPLE_BITS"))], MEASURES),
    "never-wary": (PACE, [(WARY, WARY.replace("WARY_NANOS", "WARY_NANOS / 1_000"))], MEASURES),
    "wary-for-longer": (PACE, [(WARY, WARY.replace("<", "<="))], MEASURES),
    "long-unmeasured": (PACE, [("worker.was_long || now", "now")], AFTER_LONG),
    "long-by-chance": (PACE, [(IS_LONG, IS_LONG.replace(">=", ">"))], AFTER_LONG),
    "long-for-many": (PACE, [(IS_LONG, IS_LONG.replace(" * (1 + u64::from(self.more))", ""))], AFTER_LONG),
    "long-for-ever": (PACE, [(IS_LONG, IS_LONG.replace("was_long =", "was_long |="))], AFTER_LONG),
    "same-lot": (PACE, [(DRAWS, "self.lot = mix(0, 0).wrapping_add(1);")], MEASURES),
    "regular-lots": (PACE, [(DRAWS, "self.lot = self.lot.wrapping_add(1 << (64 - SAMPLE_BITS));")], ORDERS),
    "measures-beside": (PACE, [("        self.is_timed = false;\n", "")], BESIDES),
    "exchange-unmeasured": (PACE, [(TIMED, TIMED.replace("self.is_timed", "self.is_timed && pool.habits.is_none()"))], TIME),
    "exchange-measured": (PACE, [(TIMED, TIMED.replace("self.is_timed", "self.is_timed || pool.habits.is_some()"))], TIME),
    "starts-with-pool": (POOL, [(STARTS, "        worker.finish(start);\n")], START),
    "starts-without-clock": (POOL, [(STARTS, "")], START),
    "rests-without-clock": (POOL, [("                    if watch.called == 0 { worker.wake(); }\n", "")], RESTED),
    "waits-without-clock": (POOL, [("        worker.wake();\n        self.leave_watch(worker);\n", "        self.leave_watch(worker);\n")], REPORTED),
    "called-without-clock": (PACE, [("        self.wake();\n        Some(report)\n", "        Some(report)\n")], ANSWER),
    "called-still-watches": (POOL, [("        self.leave(watch, worker);\n        Ok(Duty::Act(report))\n", "        self.hand_over(watch, worker);\n        Ok(Duty::Act(report))\n")], ANSWER),
    "found-without-hand-over": (POOL, [("        if let Duty::Act(_) = duty { self.hand_over(watch, worker); }\n", "        drop(watch);\n")], TOGETHER),
    "rest-without-hand-over": (POOL, [("                self.hand_over(watch, worker);\n                return Ok(duty);\n", "                drop(watch);\n                return Ok(duty);\n")], TOGETHER),
    "queue-after-close": (POOL, [(CLOSE, "")], GONE),
    "timeless": (PACE, [("    fn needs_time(&self) -> bool { true }\n", "    fn needs_time(&self) -> bool { false }\n")], EMPTY),
    "never-allowed": (SERVER, [("    if pool.admission_wait.is_none() { pool.call_on_demand(cpus.get(), workers); }\n", "    let _ = &pool;\n")], WIRED),
    "allowed-everywhere": (SERVER, [("    if pool.admission_wait.is_none() { pool.call_on_demand(cpus.get(), workers); }\n", "    if pool.admission_wait.is_none() { pool.call_on_demand(1, workers); }\n")], WIRED),
    "allowed-wakeable": (SERVER, [("    if pool.admission_wait.is_none() { pool.call_on_demand(cpus.get(), workers); }\n", "    pool.call_on_demand(cpus.get(), workers);\n")], WIRED),
    # When a worker lets others run.
    "works-longer": (PACE, [(TIRED, TIRED.replace(">=", ">"))], TIRES),
    "never-fresh": (PACE, [(TIRED, TIRED.replace(">= self.work_nanos", "< u64::MAX"))], TIRES),
    "one-limit": (PACE, [("    factor * WORK_NANOS\n", "    let _ = factor;\n    WORK_NANOS\n")], LONGER),
    "limit-grows-late": (PACE, [("0 | 1 => 1, 2 | 3 => 2,", "0..=2 => 1, 3 => 2,")], LONGER),
    "limit-grows-early": (PACE, [("2 | 3 => 2, 4..=7 => 3,", "2 => 2, 3..=7 => 3,")], LONGER),
    "limit-stops-late": (PACE, [("4..=7 => 3, _ => 4 }", "4..=8 => 3, _ => 4 }")], LONGER),
    "limit-goes-on": (PACE, [("4..=7 => 3, _ => 4 }", "4..=7 => 3, 8..=15 => 4, _ => 5 }")], LONGER),
    "limit-not-passed": (PACE, [("OnDemand::with_limit(epoch, self.work_nanos)", "OnDemand::with_limit(epoch, WORK_NANOS)")], LONGER),
    "limit-of-own-cpus": (PACE, [("        let system_cpus = count_system_cpus().unwrap_or(cpus);\n", "        let system_cpus = cpus;\n")], LONGER),
    "wrong-list": (PACE, [("/sys/devices/system/cpu/online", "/sys/devices/system/cpu/in-use")], LONGER),
    "counts-the-ends": (PACE, [("last.checked_sub(first)?", "last.checked_sub(first.min(0))?")], LISTS),
    "counts-the-gaps": (PACE, [(")?.checked_add(1)?;\n    }\n    Some(count)", ")?;\n    }\n    Some(count)")], LISTS),
    "single-cpu-unknown": (PACE, [("range.split_once('-').unwrap_or((range, range));", "range.split_once('-')?;")], LISTS),
    "list-with-line-end": (PACE, [("list.trim_ascii().split(',')", "list.split(',')")], LISTS),
    "count-stops-at-the-top": (PACE, [(")?.checked_add(1)?;\n    }\n    Some(count)", ")?.saturating_add(1);\n    }\n    Some(count)")], LISTS),
    "wait-is-work": (PACE, [(PAUSED, "")], TIRES),
    "short-wait-counts": (PACE, [(PAUSED, PAUSED.replace("PAUSE_NANOS", "PAUSE_NANOS - 1_000"))], TIRES),
    "longer-wait-needed": (PACE, [(PAUSED, PAUSED.replace(">=", ">"))], TIRES),
    "timeless-worker-goes-on": (PACE, [("        let Some(now) = now else { return true };\n", "        let Some(now) = now else { return false };\n")], TIRES),
    "advance-goes-on": (PACE, [("    fn needs_break(&mut self, is_over: bool, _now: Option<Instant>) -> bool { is_over }\n", "    fn needs_break(&mut self, is_over: bool, _now: Option<Instant>) -> bool { let _ = is_over; false }\n")], FREELY),
    "yields-alone": (POOL, [(ALLOWED, "let has_break = worker.needs_break(is_over, now) && (self.is_crowded(spare) || spare != usize::MAX);")], YIELDS),
    "yields-early": (POOL, [(ALLOWED, "let has_break = self.is_crowded(spare);")], YIELDS),
    "turn-through-wait": (POOL, [("worker.busy_for(start, now)", "now.duration_since(start)")], LOOKS_LATER),
    "busy-through-wait": (PACE, [(BUSY, BUSY.replace(".max(self.resumed)", ""))], TURNS),
    "busy-since-wait": (PACE, [(BUSY, BUSY.replace("nanos(start, self.epoch).max(self.resumed)", "nanos(start, self.epoch).min(self.resumed).max(self.resumed)"))], TURNS),
    "break-forgotten": (POOL, [(ENDED, "        let _ = (start, worker);\n")], YIELDS),
    # Workers save breaks while there are many overlaps, and for a while after a long break.
    "never-saves": (PACE, [(SAVES, "        worker.saves_breaks = false;\n")], SAVING),
    "always-saves": (PACE, [(SAVES, "        worker.saves_breaks = true;\n")], SAVING),
    "saves-only-with-overlaps": (PACE, [(SAVES, "        worker.saves_breaks = self.on_demand_from != u64::MAX;\n")], SAVING),
    "saves-only-after-long": (PACE, [(SAVES, "        worker.saves_breaks = now < self.saves_breaks_until;\n")], SAVING),
    "saves-only-on-demand": (PACE, [(SAVES, SAVES.replace("self.on_demand_from != u64::MAX", "is_on_demand"))], SAVING),
    "saves-for-longer": (PACE, [(SAVES, SAVES.replace("now < ", "now <= "))], SAVING),
    "saves-for-ever": (PACE, [("self.saves_breaks_until = now.saturating_add(self.saving);", "self.saves_breaks_until = now.max(u64::MAX);")], SAVING),
    # They do so for longer if another program stays.
    "stays-unnoticed": (PACE, [(IS_SOON, "            let is_soon = self.saving == u64::MAX;\n")], STAYS),
    "always-stays": (PACE, [(IS_SOON, "            let is_soon = self.saving != 0;\n")], STAYS),
    "soon-for-longer": (PACE, [(IS_SOON, IS_SOON.replace("< self.saving;", "<= self.saving;"))], STAYS),
    "soon-for-less": (PACE, [(IS_SOON, IS_SOON.replace("< self.saving;", "< self.saving / 2;"))], STAYS),
    "longer-each-time": (PACE, [(AGAIN_LONG, "        if now != u64::MAX {\n"), (IS_SOON, IS_SOON.replace("now - self.saves_breaks_until", "now.saturating_sub(self.saves_breaks_until)"))], STAYS),
    "only-first-counts": (PACE, [(AGAIN_LONG, "        if now < self.saves_breaks_until { return; }\n" + AGAIN_LONG)], STAYS),
    "no-longer": (PACE, [(TWICE, "self.saving.min(MAX_SAVING_NANOS)")], STAYS),
    "longer-without-limit": (PACE, [(TWICE, "2 * self.saving")], STAYS),
    "limit-at-half": (PACE, [(TWICE, TWICE.replace("MAX_SAVING_NANOS", "MAX_SAVING_NANOS / 2"))], STAYS),
    "long-too-late": (PACE, [(">= LONG_BREAK_NANOS)", "> LONG_BREAK_NANOS)")], LONG_BREAK),
    "long-without-clock": (PACE, [("let is_long = start.map_or(false, |start|", "let is_long = start.map_or(true, |start|")], LONG_BREAK),
    "advance-saves": (PACE, [("_now: Option<Instant>) -> bool { false }\n    fn finish", "_now: Option<Instant>) -> bool { true }\n    fn finish")], LONG_BREAK),
    "saver-asks-often": (PACE, [(TIRED, "")], TIRES),
    "saver-asks-every-step": (PACE, [(TIRED, TIRED.replace("is_over && ", ""))], TIRES),
    "asks-every-step": (PACE, [("        self.asked = now;\n        true\n", "        true\n")], FREELY),
    "asks-later": (PACE, [(DUE, DUE.replace("< 1_000", "<= 1_000"))], FREELY),
    "break-is-turn": (PACE, [("        self.asked = self.resumed;\n", "")], FREELY),
    "wait-is-no-turn": (PACE, [(TIRED, TIRED.replace("if self.saves_breaks {", "if self.saves_breaks || self.asked > 0 {"))], FREELY),
    "nobody-told": (POOL, [(ENDED, "        worker.end_break(start, now);\n")], TELLS),
    "always-told": (POOL, [(ENDED, "        worker.end_break(start, now);\n        self.save_breaks(now);\n")], TELLS),
    "turn-never-over": (POOL, [(GOES_ON, GOES_ON.replace("{ return now; }", "{ *start = now; return now; }"))], STEPS),
    "turn-over-for-ever": (POOL, [(BEGINS_TURN, "")], STEPS),
    "looks-every-step": (POOL, [(GOES_ON, GOES_ON.replace("return now;", "return now.map(|now| self.end_turn(now, turn));"))], LOOKS_LATER),
    # A break ends the turn too.
    "break-keeps-turn": (POOL, [(BEGINS_TURN, "        if is_over { *start = now; }\n")], STEPS),
    "break-without-look": (POOL, [(LOOK, "        let mut now = if is_over { now.map(|now| self.end_turn(now, turn)) } else { now };\n")], LOOKS_FIRST),
    "own-long-break-missed": (PACE, [(OWN_LONG, "")], LONG_BREAK),
    "short-break-forgets": (PACE, [(OWN_LONG, "        self.saves_breaks = is_long;\n")], LONG_BREAK),
    # Each kind of worker decides by itself whether to call another one.
    "advance-never-calls": (PACE, [("{ watch.watchers == 0 && watch.call() }", "{ watch.watchers == usize::MAX && watch.call() }")], CLOSED),
    "advance-always-calls": (PACE, [("{ watch.watchers == 0 && watch.call() }", "{ watch.call() }")], CLOSED),
    "watcher-not-called": (PACE, [("            Need::Watcher => watch.call(),\n", "            Need::Watcher => false,\n")], CLOSED),
    "watcher-not-woken": (PACE, [("            Need::Watcher => watch.call(),\n", "            Need::Watcher => { let _ = watch.call(); false }\n")], CLOSED),
    "nothing-wakes": (PACE, [("            Need::Nothing => false,\n", "            Need::Nothing => true,\n")], CLOSED),
    # The client has to read before the rest of a response fits.
    "no-cover-rest": (LIB, [("    send_rest(stream, wire, sent, reuse, config, crew)\n", "    send_rest(stream, wire, sent, reuse, config, None)\n")], CLIENT),
    "no-spare": (SERVER, [("    workers.saturating_sub(cpus.get())\n", "    workers.saturating_sub(cpus.get()) * 0\n")], WIRED),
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

"""Break a rule that chooses how many workers go on, or for how many CPUs both steps are, then check that a test rejects it."""
import sys
from pathlib import Path

PACE, SERVER, POOL = Path("src/pool/pace.rt"), Path("src/server.rt"), Path("src/pool.rt")
LEAVE = "        worker.wake();\n        self.leave_watch(worker);\n"
ACCEPTS = "    matches!(cpus, Some(cpus) if cpus <= 2 && workers >= cpus)\n"
FEW_CPUS, ACCEPT = "only_several_workers_on_few_cpus_call_on_demand", "the_workers_accept_only_on_few_cpus"
TAKE = "        let busy = mem::take(&mut self.busy);\n"
PERCENT = "        let percent = if self.regulars == 1 { FULL_PERCENT } else { SPARE_PERCENT };\n"
SHARE = "        self.regulars = if self.cpus > 1 && busy > time / 100 * percent { 2 } else { 1 };\n"
MOST = "const MAX_CPUS: usize = 2;\n"
ADD = "        self.busy = self.busy.saturating_add(mem::take(&mut worker.worked));\n"
PLACES = "        if self.is_on_demand(worker.now) { self.regulars } else { WATCHERS }\n"
WORKED = "        self.worked = self.done.saturating_sub(self.began);\n"
BEGIN = "        self.began = self.now;\n        self.worked = 0;\n"
RULE, CALLS = "as_many_workers_go_on_as_the_load_needs", "workers_call_on_demand_only_with_many_overlaps"
# On which CPUs the tests of a control run.
CPUS = {}
# file, [(old, new)], name of a test that must fail
CONTROLS = {
    "none": None,
    "never-helps": (PACE, [(SHARE, SHARE.replace("{ 2 }", "{ 1 }"))], RULE),
    "helps-early": (PACE, [(SHARE, SHARE.replace("busy > ", "busy >= "))], RULE),
    "helps-on-one-cpu": (PACE, [(SHARE, SHARE.replace("self.cpus > 1", "self.cpus > 0"))], RULE),
    "helps-from-the-lower-limit": (PACE, [(PERCENT, PERCENT.replace("{ FULL_PERCENT }", "{ SPARE_PERCENT }"))], RULE),
    "helps-to-the-upper-limit": (PACE, [(PERCENT, PERCENT.replace("{ SPARE_PERCENT }", "{ FULL_PERCENT }"))], RULE),
    "never-rests": (PACE, [(SHARE, SHARE.replace("{ 1 }", "{ self.regulars }"))], RULE),
    "keeps-the-sum": (PACE, [(TAKE, TAKE.replace("mem::take(&mut self.busy)", "self.busy"))], RULE),
    "calls-with-three-cpus": (PACE, [(MOST, MOST.replace("2", "3"))], FEW_CPUS),
    "accepts-with-three-cpus": (SERVER, [(ACCEPTS, ACCEPTS.replace("cpus <= 2", "cpus <= 3"))], ACCEPT),
    "counts-twice": (PACE, [(ADD, ADD.replace("mem::take(&mut worker.worked)", "worker.worked"))], RULE),
    "counts-nothing": (PACE, [(ADD, ADD.replace("mem::take(&mut worker.worked)", "mem::take(&mut worker.worked).min(0)"))], RULE),
    "counts-the-start": (PACE, [(BEGIN, BEGIN.replace("        self.worked = 0;\n", ""))], RULE),
    "counts-one-moment": (PACE, [(WORKED, WORKED.replace("self.began)", "self.done)"))], RULE),
    "always-one": (PACE, [(PLACES, PLACES.replace("self.regulars", "self.regulars.min(1)"))], RULE),
    "all-cpus": (PACE, [(PLACES, PLACES.replace("self.regulars", "self.regulars.max(self.cpus)"))], RULE),
    "bell-calls-nobody": (POOL, [(LEAVE, LEAVE.replace("self.leave_watch(worker);", "if matches!(report, Ok(Some(BELL))) { self.watch.lock().unwrap().watchers -= 1; worker.begin(); } else { self.leave_watch(worker); }"))], "close_reaches_a_resting_worker"),
    "one-in-advance": (PACE, [(PLACES, PLACES.replace("WATCHERS", "self.regulars"))], CALLS),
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

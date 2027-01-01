"""Break the rule that chooses how many workers go on, then check that a test rejects it."""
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

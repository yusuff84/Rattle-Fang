"""What a worker does at the end of a turn if too many workers are busy. Arguments: any of
after=N - it yields only if it has not yielded for N microseconds
rest    - at the end of the other turns it rests, or it takes a call that waits for another worker
none    - a worker that is late is no surprise"""
import sys
from pathlib import Path

flags = set(sys.argv[1:])
after = [int(flag[6:]) for flag in flags if flag.startswith("after=")]
assert len(after) == 1 and flags <= {f"after={after[0]}", "rest", "none"}, flags
path = Path("src/pool.rt")
text = path.read_text()


def change(old, new, count=1):
    global text
    assert text.count(old) == count, (text.count(old), old)
    text = text.replace(old, new)


# At the end of a turn. `now` is the time then.
due = ("                let is_due = match (yielded, now) {\n"
       "                    (Some(yielded), Some(now)) => now.duration_since(yielded) >= Duration::from_micros(%d),\n"
       "                    _ => true,\n                };\n" % after[0])
gives = "thread::yield_now();\n                    now = Instant::try_now().ok();\n                    yielded = now;\n"
if "rest" in flags:
    rule = due + ("                if self.is_crowded(spare) {\n                    if is_due {\n                    " + gives +
                  "                    } else { aside = true; }\n                }\n")
else:
    rule = due + "                if is_due && self.is_crowded(spare) {\n                    " + gives + "                }\n"
variables = "        let mut aside = false;\n        let mut yielded = start;\n"

if "fn work_as" in text:
    # Both parts of the change.
    change("                if !self.step_as(worker, &mut input) { return; }\n", "                if !self.step_aside(worker, &mut input, false) { return; }\n")
    change("        while self.step_as(worker, &mut input) {\n", variables + "        while self.step_aside(worker, &mut input, aside) {\n            aside = false;\n")
    change("                if self.is_crowded(spare) {\n                    thread::yield_now();\n                    now = Instant::try_now().ok();\n                }\n", rule)
    step = "    pub(super) fn step(&self, input: &mut Input) -> bool { self.step_as(&mut InAdvance, input) }\n"
    change(step, step + "\n    #[cfg(test)]\n    fn step_as<W: Worker>(&self, worker: &mut W, input: &mut Input) -> bool { self.step_aside(worker, input, false) }\n"
           "\n    #[cfg(test)]\n    fn next_report<W: Worker>(&self, worker: &mut W) -> io::Result<Option<u64>> { self.report_aside(worker, false) }\n"
           "\n    #[cfg(test)]\n    fn rest<W: Worker>(&self, worker: &mut W) -> io::Result<Duty> { self.rest_aside(worker, false) }\n")
    change("    fn step_as<W: Worker>(&self, worker: &mut W, input: &mut Input) -> bool {\n        match self.next_report(worker) {\n",
           "    fn step_aside<W: Worker>(&self, worker: &mut W, input: &mut Input, aside: bool) -> bool {\n        match self.report_aside(worker, aside) {\n")
    change("    fn next_report<W: Worker>(&self, worker: &mut W) -> io::Result<Option<u64>> {\n        loop {\n            match self.join_watch(worker)? {\n"
           "                Duty::Act(report) => return Ok(Some(report)),\n                Duty::Wait => break,\n                Duty::Look => (),\n            }\n"
           "            let ready = self.readiness.look()?;\n            if ready.is_some() && ready != Some(LISTENER_HINT) {\n"
           "                if worker.only_looks() { self.hand_over(self.watch.lock().unwrap(), worker); } else { worker.begin(); }\n                return Ok(ready);\n            }\n"
           "            match self.rest(worker)? {\n                Duty::Act(report) => return Ok(Some(report)),\n                Duty::Wait => break,\n                Duty::Look => (),\n            }\n        }\n",
           "    fn report_aside<W: Worker>(&self, worker: &mut W, aside: bool) -> io::Result<Option<u64>> {\n        let mut aside = aside;\n        loop {\n            if !aside {\n                match self.join_watch(worker)? {\n"
           "                    Duty::Act(report) => return Ok(Some(report)),\n                    Duty::Wait => break,\n                    Duty::Look => (),\n                }\n"
           "                let ready = self.readiness.look()?;\n                if ready.is_some() && ready != Some(LISTENER_HINT) {\n"
           "                    if worker.only_looks() { self.hand_over(self.watch.lock().unwrap(), worker); } else { worker.begin(); }\n                    return Ok(ready);\n                }\n            }\n"
           "            match self.rest_aside(worker, aside)? {\n                Duty::Act(report) => return Ok(Some(report)),\n                Duty::Wait => break,\n                Duty::Look => (),\n            }\n            aside = false;\n        }\n")
    change("        let duty = watch.join(worker, &self.readiness)?;\n        if let Duty::Act(_) = duty {", "        let duty = watch.join(worker, &self.readiness, false)?;\n        if let Duty::Act(_) = duty {")
    change("    fn rest<W: Worker>(&self, worker: &mut W) -> io::Result<Duty> {\n        let mut watch = self.watch.lock().unwrap();\n        let duty = watch.join(worker, &self.readiness)?;\n",
           "    fn rest_aside<W: Worker>(&self, worker: &mut W, aside: bool) -> io::Result<Duty> {\n        let mut watch = self.watch.lock().unwrap();\n        let duty = watch.join(worker, &self.readiness, aside)?;\n")
    change("    fn join<W: Worker>(&mut self, worker: &mut W, readiness: &Readiness) -> io::Result<Duty> {\n",
           "    fn join<W: Worker>(&mut self, worker: &mut W, readiness: &Readiness, aside: bool) -> io::Result<Duty> {\n")
    change("        if self.watchers >= worker.places(&mut self.pace) { return Ok(Duty::Look); }\n",
           "        let places = worker.places(&mut self.pace);\n        let places = if aside { places.min(1) } else { places };\n        if self.watchers >= places { return Ok(Duty::Look); }\n")
else:
    # Pull request 552.
    assert "none" not in flags
    change("        let mut start = Instant::try_now().ok();\n        while self.step(&mut input) {\n            let now = match input.seen.take() {\n",
           "        let mut start = Instant::try_now().ok();\n" + variables + "        while self.step_aside(&mut input, aside) {\n            aside = false;\n            " + "let mut now" + " = match input.seen.take() {\n")
    change("            // Nobody waits for this worker here. Later the kernel may stop it in the middle of a request.\n"
           "            start = if self.is_crowded(spare) {\n                thread::yield_now();\n                Instant::try_now().ok()\n            } else { now };\n",
           rule.replace("\n    ", "\n").replace("                if self", "            if self", 1) + "            start = now;\n")
    change("    pub(super) fn step(&self, input: &mut Input) -> bool {\n        match self.next_report() {\n",
           "    pub(super) fn step(&self, input: &mut Input) -> bool { self.step_aside(input, false) }\n\n    fn step_aside(&self, input: &mut Input, aside: bool) -> bool {\n        match self.next_report(aside) {\n")
    change("    fn next_report(&self) -> io::Result<Option<u64>> {\n        if !self.join_watch(false) {\n            let ready = self.readiness.look()?;\n"
           "            if ready.is_some() && ready != Some(LISTENER_HINT) { return Ok(ready); }\n            if !self.join_watch(true) { return Ok(Some(BELL)); }\n        }\n",
           "    fn next_report(&self, aside: bool) -> io::Result<Option<u64>> {\n        if aside {\n            if !self.join_places(true, 1) { return Ok(Some(BELL)); }\n        } else if !self.join_places(false, WATCHERS) {\n            let ready = self.readiness.look()?;\n"
           "            if ready.is_some() && ready != Some(LISTENER_HINT) { return Ok(ready); }\n            if !self.join_places(true, WATCHERS) { return Ok(Some(BELL)); }\n        }\n")
    change("    fn join_watch(&self, may_rest: bool) -> bool {\n        let mut watch = self.watch.lock().unwrap();\n        if watch.watchers < WATCHERS {\n",
           "    fn join_places(&self, may_rest: bool, places: usize) -> bool {\n        let mut watch = self.watch.lock().unwrap();\n        if watch.watchers < places {\n")
    step = "    pub(super) fn step(&self, input: &mut Input) -> bool { self.step_aside(input, false) }\n"
    change(step, step + "\n    #[cfg(test)]\n    fn join_watch(&self, may_rest: bool) -> bool { self.join_places(may_rest, WATCHERS) }\n")
path.write_text(text)
if "none" in flags:
    path = Path("src/pool/pace.rt")
    text = path.read_text()
    change("        let is_late = worker.only_looks && watchers != 0;\n", "        let is_late = false;\n")
    path.write_text(text)

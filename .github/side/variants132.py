"""A worker that is one too many rests instead of yielding, if another one waits for reports. In Linux 7.0 a yield costs a thread the rest of its time slice.
Arguments: how many reports of a turn show that the handlers are fast (1 for always), and the rule for a late worker: twice (as it is), none or first."""
import sys
from pathlib import Path

many, rule = int(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "twice"
path = Path("src/pool.rt")
text = path.read_text()


def change(old, new, count=1):
    global text
    assert text.count(old) == count, (text.count(old), old)
    text = text.replace(old, new)


if "fn work_as" in text:
    # Both parts of the change.
    change("                if !self.step_as(worker, &mut input) { return; }\n", "                if !self.step_aside(worker, &mut input, false) { return; }\n")
    change("        while self.step_as(worker, &mut input) {\n",
           "        let mut reports = 0_u32;\n        let mut aside = false;\n        while self.step_aside(worker, &mut input, aside) {\n            aside = false;\n            reports += 1;\n")
    change("                if self.is_crowded(spare) {\n                    thread::yield_now();\n                    now = Instant::try_now().ok();\n                }\n                start = now;\n",
           "                if self.is_crowded(spare) {\n                    aside = reports >= MANY_IN_TURN;\n                    if !aside {\n                        thread::yield_now();\n                        now = Instant::try_now().ok();\n"
           "                    }\n                }\n                start = now;\n                reports = 0;\n")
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
    assert rule == "twice"
    change("        let mut start = Instant::try_now().ok();\n        while self.step(&mut input) {\n",
           "        let mut start = Instant::try_now().ok();\n        let mut reports = 0_u32;\n        let mut aside = false;\n        while self.step_aside(&mut input, aside) {\n            aside = false;\n            reports += 1;\n")
    change("            start = if self.is_crowded(spare) {\n                thread::yield_now();\n                Instant::try_now().ok()\n            } else { now };\n",
           "            let is_crowded = self.is_crowded(spare);\n            aside = is_crowded && reports >= MANY_IN_TURN;\n            reports = 0;\n"
           "            start = if is_crowded && !aside {\n                thread::yield_now();\n                Instant::try_now().ok()\n            } else { now };\n")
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
change("const TURN_MICROS: u64 = 100;\n", f"const TURN_MICROS: u64 = 100;\nconst MANY_IN_TURN: u32 = {many};\n")
path.write_text(text)
if rule != "twice":
    path = Path("src/pool/pace.rt")
    text = path.read_text()
    if rule == "none":
        change("        let is_late = worker.only_looks && watchers != 0;\n", "        let is_late = false;\n")
    else:
        assert rule == "first"
        change("        if is_late && self.was_late { ", "        if is_late && (self.was_late || self.taken != 0) { ")
    path.write_text(text)

"""What a worker does at the end of a turn if too many workers are busy. Arguments: any of
yield  - it yields if nobody waits for reports, as it does now, and rests only otherwise
turns  - it also rests after 10 turns if another one waits, before the kernel stops it in the middle of a request
hand   - like turns, and on demand it calls another one first
none   - a worker that is late is no surprise"""
import sys
from pathlib import Path

flags = set(sys.argv[1:])
assert flags <= {"yield", "turns", "hand", "none"}, flags
path = Path("src/pool.rt")
text = path.read_text()


def change(old, new, count=1):
    global text
    assert text.count(old) == count, (text.count(old), old)
    text = text.replace(old, new)


# At the end of a turn. `now` is the time then.
rule = "                if self.is_crowded(spare) {\n"
if "yield" in flags:
    rule += ("                    aside = self.is_watched();\n"
             "                    if !aside {\n                        thread::yield_now();\n                        now = Instant::try_now().ok();\n                    }\n")
else:
    rule += "                    aside = true;\n"
rule += "                }\n"
if flags & {"turns", "hand"}:
    rule += "                turns += 1;\n                if turns >= 10 { aside = true; }\n                if aside { turns = 0; }\n"
variables = "        let mut aside = false;\n" + ("        let mut turns = 0_u32;\n" if flags & {"turns", "hand"} else "")
watched = "    #[allow(dead_code)]\n    fn is_watched(&self) -> bool { self.watch.lock().unwrap().watchers != 0 }\n\n"
anchor = "    /// Whether more workers are busy than there are CPUs.\n"
if "yield" in flags: change(anchor, watched + anchor)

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
    call = "" if "hand" not in flags else ("        let calls = aside && watch.watchers == 0 && watch.call();\n        if calls { self.call.notify_one(); }\n")
    change("    fn rest<W: Worker>(&self, worker: &mut W) -> io::Result<Duty> {\n        let mut watch = self.watch.lock().unwrap();\n        let duty = watch.join(worker, &self.readiness)?;\n",
           "    fn rest_aside<W: Worker>(&self, worker: &mut W, aside: bool) -> io::Result<Duty> {\n        let mut watch = self.watch.lock().unwrap();\n" + call + "        let duty = watch.join(worker, &self.readiness, aside)?;\n")
    if "hand" in flags:
        # The call is for another worker, so this one has to sleep once before it takes any.
        change("        while watch.called == 0 && watch.retiring == 0 {\n            let watchers = watch.watchers;\n",
               "        let mut calls = calls;\n        while calls || watch.called == 0 && watch.retiring == 0 {\n            calls = false;\n            let watchers = watch.watchers;\n")
    change("    fn join<W: Worker>(&mut self, worker: &mut W, readiness: &Readiness) -> io::Result<Duty> {\n",
           "    fn join<W: Worker>(&mut self, worker: &mut W, readiness: &Readiness, aside: bool) -> io::Result<Duty> {\n")
    change("        if self.watchers >= worker.places(&mut self.pace) { return Ok(Duty::Look); }\n",
           "        let places = worker.places(&mut self.pace);\n        let places = if aside { places.min(1) } else { places };\n        if self.watchers >= places { return Ok(Duty::Look); }\n")
else:
    # Pull request 552.
    assert not flags & {"hand", "none"}
    change("        let mut start = Instant::try_now().ok();\n        while self.step(&mut input) {\n            let now = match input.seen.take() {\n",
           "        let mut start = Instant::try_now().ok();\n" + variables + "        while self.step_aside(&mut input, aside) {\n            aside = false;\n            " + ("let mut now" if "yield" in flags else "let now") + " = match input.seen.take() {\n")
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

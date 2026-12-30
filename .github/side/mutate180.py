"""Each of these mistakes in the schedule must make a test fail. Argument: the repository."""
import subprocess, sys
from pathlib import Path

root = Path(sys.argv[1])
GO = ["go", "test", "benchmarks/client/main.go", "benchmarks/client/main_test.go"]
PYTHON = [sys.executable, "-I", "-m", "unittest", "discover", "-s", "benchmarks", "-p", "test_run.py"]
PHASES = [sys.executable, "-I", "-m", "unittest", "discover", "-s", "benchmarks", "-p", "test_startup*.py"]
RULE = "s.batch - worker*s.batch/min(s.clients, s.batch)%s.batch"
FIRST = "batch - worker * batch // min(clients, batch) % batch if rated else batch"
CASES = [
    ("client: the groups of before", "benchmarks/client/main.go", RULE, "s.batch - worker*s.batch/s.clients", GO),
    ("client: all together", "benchmarks/client/main.go", RULE, "s.batch", GO),
    ("client: no wrap for more clients", "benchmarks/client/main.go", RULE, "s.batch - worker*s.batch/min(s.clients, s.batch)", GO),
    ("client: uneven for fewer clients", "benchmarks/client/main.go", RULE, "s.batch - worker%s.batch", GO),
    ("harness: the groups of before", "benchmarks/run.py", FIRST, "batch - worker * batch // clients if rated else batch", PYTHON),
    ("harness: uneven for fewer clients", "benchmarks/run.py", FIRST, "batch - worker % batch if rated else batch", PYTHON),
    ("harness: connections not in order", "benchmarks/run.py", "return sorted(1 + math.ceil(max(0, per_client", "return list(1 + math.ceil(max(0, per_client", PYTHON),
    ("harness: the last client is the shortest", "benchmarks/run.py", "first = min(first_batch(worker, clients, batch, rated) for worker in range(clients))",
     "first = first_batch(clients - 1, clients, batch, rated)", PYTHON),
    ("report: the order of the output", "benchmarks/run.py", "places = sorted(request * clients + worker for", "places = sorted(worker * per_client + request for", PYTHON),
    ("report: not in order", "benchmarks/run.py", "places = sorted(request * clients + worker for", "places = list(request * clients + worker for", PYTHON),
    ("report: the largest number", "benchmarks/run.py", "return min((later - earlier - 1 for", "return max((later - earlier - 1 for", PYTHON),
    ("report: one too many", "benchmarks/run.py", "return min((later - earlier - 1 for", "return min((later - earlier for", PYTHON),
    ("report: requests without a connect", "benchmarks/run.py", "if dial_ns[worker * per_client + request] > 0)", "if dial_ns[worker * per_client + request] >= 0)", PYTHON),
    ("report: no number", "benchmarks/run.py", 'load["min_requests_between_connects"] = requests_between_connects(raw["dial_ns"], clients)', "pass", PHASES),
    ("startup diagnostic: the new rule for the pinned client", "benchmarks/startup_phases.py", "first = batch - worker * batch // clients if rate else batch",
     "first = batch - worker * batch // min(clients, batch) % batch if rate else batch", PHASES),
]


def passes(command):
    return subprocess.run(command, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


bad = [name for name, command in (("go", GO), ("test_run", PYTHON), ("startup", PHASES)) if not passes(command)]
print("without a mistake:", "failed " + ", ".join(bad) if bad else "passed", flush=True)
missed = []
for name, path, old, new, command in CASES:
    file = root / path
    text = file.read_text()
    assert text.count(old) == 1, (name, text.count(old))
    file.write_text(text.replace(old, new))
    try:
        found = not passes(command)
    finally:
        file.write_text(text)
    print("found " if found else "MISSED", name, flush=True)
    missed += [] if found else [name]
sys.exit(1 if bad or missed else 0)

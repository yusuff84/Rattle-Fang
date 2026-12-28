"""Break one rule of accepting on few CPUs, then check that a test rejects it."""
import sys
from pathlib import Path

SERVER = Path("src/server.rt")
RULE = "{ matches!(cpus, Some(cpus) if cpus <= 3 && workers >= cpus) }"
ONLY = "the_workers_accept_only_on_few_cpus"
# On which CPUs the tests of a control run.
CPUS = {}
# file, [(old, new)], name of a test that must fail
CONTROLS = {
    "none": None,
    "two-cpus": (SERVER, [(RULE, RULE.replace("<= 3", "<= 2"))], ONLY),
    "four-cpus": (SERVER, [(RULE, RULE.replace("<= 3", "<= 4"))], ONLY),
    "few-workers": (SERVER, [(RULE, RULE.replace(" && workers >= cpus", " && workers >= 1"))], ONLY),
    "more-workers": (SERVER, [(RULE, RULE.replace("workers >= cpus", "workers > cpus"))], ONLY),
    "unknown-cpus": (SERVER, [(RULE, RULE.replace("{ matches!", "{ cpus.is_none() || matches!"))], ONLY),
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

"""Break one rule of the last response and of the end of its connection, then check that a test rejects it."""
import sys
from pathlib import Path

LIB, POOL, READINESS = Path("src/lib.rt"), Path("src/pool.rt"), Path("src/readiness.rt")
HELD, SERIAL, WORKER, CLOSE = "only_the_last_response_waits_for", "one_connection_at_a_time_keeps", "a_worker_delivers_the_last_response", "a_connection_loses_its_registration"
# This test asks right after the exchange whether the response has arrived, so it also notices a response of an open connection that is held back.
ALSO = {"always-last": ("a_reset_that_comes_with_a_request",), "reversed": ("a_reset_that_comes_with_a_request",)}
SENDS = "    let sent = send_now(stream, wire, !reuse)?;\n"
# file, [(old, new)], name of the test that must fail
CONTROLS = {
    "none": None,
    "no-hold": (READINESS, [("DONT_WAIT_OR_SIGNAL_YET: u32 = 0xc040", "DONT_WAIT_OR_SIGNAL_YET: u32 = 0x4040")], HELD),
    "never-last": (LIB, [(SENDS, SENDS.replace("!reuse", "false"))], HELD),
    "always-last": (LIB, [(SENDS, SENDS.replace("!reuse", "true"))], HELD),
    "reversed": (LIB, [(SENDS, SENDS.replace("!reuse", "reuse"))], HELD),
    "serial-close": (LIB, [("Some(Next::Close) => { wrote = true; may_linger = false; break; }", "Some(Next::Close) => return result,")], SERIAL),
    "serial-end": (LIB, [("        let _ = stream.shutdown(std::net::Shutdown::Write);\n    }\n    result\n", "    }\n    result\n")], SERIAL),
    "worker-close": (POOL, [("Next::Close => { lease.connection.served = served + 1; return self.end(lease); }", "Next::Close => { lease.connection.served = served + 1; return self.release(lease); }")], WORKER),
    "worker-finish": (POOL, [("            return if lease.connection.served == 0 { self.release(lease) } else { self.end(lease) };\n", "            return self.release(lease);\n")], WORKER),
    "worker-end": (POOL, [("        let _ = lease.connection.stream.shutdown(Shutdown::Write);\n        self.release(lease);\n", "        self.release(lease);\n")], WORKER),
    "still-watched": (POOL, [("            let _ = self.readiness.remove(connection.stream.as_raw_fd());\n", "")], CLOSE),
}

if __name__ == "__main__":
    name, *result = sys.argv[1:]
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
        passed = [line for line in lines if line.startswith("ok ")]
        if control is None:
            ok = status == 0 and len(passed) == 386
        else:
            # The code must build and pass the prover, and the named test must fail. Only the tests that ALSO names may fail with it.
            failed = {line.split()[1].rstrip(":") for line in lines if line.startswith("FAILED  fang::")}
            known = (control[2], *ALSO.get(name, ()))
            ok = status != 0 and any(control[2] in test for test in failed) and all(any(part in test for part in known) for test in failed) and len(passed) == 386 - len(failed) and "goals that" not in log and "panicked" in log and not any(line.startswith("error") for line in lines)
        print(name, "status", status, "expected", control and control[2], "passed", len(passed), "->", "ok" if ok else "WRONG")
        print("\n".join([line for line in lines if "panicked" in line or line.startswith(("not ok", "FAILED", "error"))][:12]))
        if not ok:
            print(log[-6000:])
        raise SystemExit(not ok)

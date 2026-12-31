"""Take one of the two corrections out again and check that its test, and only this test, notices it."""
import sys
from pathlib import Path

CONTROLS = {
    "connection": ("        if connection.registered { let _ = self.readiness.remove(connection.stream.as_raw_fd()); }\n        drop(connection);\n",
                   "        drop(connection);\n", "a_connection_loses_its_registration_before_its_socket_closes"),
    "listener": ("        if let Some(listener) = shared { let _ = self.readiness.remove(listener.as_raw_fd()); }\n",
                 "        drop(shared);\n", "a_listener_loses_its_registration_before_it_closes"),
}
old, new, test = CONTROLS[sys.argv[1]]
if len(sys.argv) == 2:
    path = Path("src/pool.rt")
    text = path.read_text()
    assert text.count(old) == 1, text.count(old)
    path.write_text(text.replace(old, new))
else:
    status, lines = int(sys.argv[2]), Path(sys.argv[3]).read_text(errors="replace").splitlines()
    failed = [line for line in lines if line.startswith("FAILED") and "fang::" in line]
    passed = sum(line.startswith("ok ") for line in lines)
    ok = status != 0 and len(failed) == 1 and test in failed[0] and passed == 488
    print("\n".join(failed[:10]))
    print(f"{sys.argv[1]}: status {status}, {passed} tests passed ->", "ok" if ok else "WRONG")
    raise SystemExit(not ok)

"""Take the change out again and check that the new test notices it."""
import sys
from pathlib import Path

NAME = "a_connection_loses_its_registration_before_its_socket_closes"
if len(sys.argv) == 1:
    path = Path("src/pool.rt")
    text = path.read_text()
    line = "        if connection.registered { let _ = self.readiness.remove(connection.stream.as_raw_fd()); }\n        drop(connection);\n"
    assert text.count(line) == 1
    path.write_text(text.replace(line, "        drop(connection);\n"))
else:
    status, lines = int(sys.argv[1]), Path(sys.argv[2]).read_text(errors="replace").splitlines()
    failed = [line for line in lines if line.startswith("not ok") or "FAILED" in line]
    passed = sum(line.startswith("ok ") for line in lines)
    ok = status != 0 and any(NAME in line for line in failed) and not any(line.startswith("ok ") and NAME in line for line in lines) and passed == 382
    print("\n".join(failed[:10]))
    print(f"status {status}, {passed} tests passed ->", "ok" if ok else "WRONG")
    raise SystemExit(not ok)

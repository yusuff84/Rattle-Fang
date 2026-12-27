"""Remove the notice that an expired checkout passes on, and require its tests to fail."""

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MESSAGE = "B still sleeps beside a free slot"

# Package: source, test target, the condition kept without its notice, and the tests that must fail.
CASES = {
    "fang-postgres": ("src/pool.rt", "protocol_test",
        "if state.available() { self.room.notify_one(); }", "if state.available() { }",
        {"fang_postgres::pool::checkout_tests::expired_waiter_passes_on_an_idle_session",
         "fang_postgres::pool::checkout_tests::expired_waiter_passes_on_a_free_slot"}),
    "fang-mysql": ("src/pool.rt", "mysql_test",
        "|| state.slots < self.capacity { self.available.notify_one(); }", "|| state.slots < self.capacity { }",
        {"fang_mysql::pool::handoff_tests::expired_waiter_passes_on_a_free_slot"}),
    "fang-http-client": ("src/client.rt", "http_client_test",
        "|| state.slots<self.capacity{self.available.notify_one();}", "|| state.slots<self.capacity{}",
        {"fang_http_client::client::pool_tests::expired_waiter_passes_on_an_idle_connection",
         "fang_http_client::client::pool_tests::expired_waiter_passes_on_a_free_slot"}),
}


def run(package, target, flags):
    return subprocess.run(
        ["bazel", "test", "--color=no", "--sandbox_default_allow_network=false", "--test_output=errors",
         "--override_module=rattle=" + os.environ["RATTLE_WORKSPACE"], *flags, "//:" + target],
        cwd=package, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )


def main():
    name, *flags = sys.argv[1:]
    source, target, old, new, expected = CASES[name]
    package = ROOT / "packages" / name
    source = package / source
    original = source.read_text()
    if original.count(old) != 1:
        raise SystemExit(f"Expected one occurrence of {old!r}")
    try:
        source.write_text(original.replace(old, new))
        control = run(package, target, flags)
    finally:
        source.write_text(original)
    failed = set(re.findall(r"^FAILED\s+(\S+): panicked$", control.stdout, re.MULTILINE))
    count = re.search(r"^\d+ passed, (\d+) failed$", control.stdout, re.MULTILINE)
    # Bazel exits with 3 when the build passed and a test failed.
    if (control.returncode != 3 or failed != expected or not count or int(count.group(1)) != len(expected)
            or control.stdout.count(MESSAGE) != len(expected)):
        print(control.stdout)
        raise SystemExit("Expected only the handoff tests to fail without the notice")
    print(f"Without the notice: {MESSAGE!r} in {sorted(failed)}")
    restored = run(package, target, flags)
    if restored.returncode != 0:
        print(restored.stdout)
        raise SystemExit("Expected the restored source to pass")
    print("Restored source passes")


if __name__ == "__main__":
    main()

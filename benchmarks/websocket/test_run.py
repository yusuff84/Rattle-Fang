import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import run

SESSIONS = 64
BACKLOG = 4096
METADATA = {"commit": "a" * 40, "cpu_model": "test", "placement": {"shared": ((0,), (0,))}, "replayed_samples": 0}
SERVER = """#!{python}
import sys
print("READY 4321", flush=True)
sys.stdin.read()
"""
CLIENT = """#!{python}
from pathlib import Path
import sys
arguments = dict(zip(sys.argv[1::2], sys.argv[2::2]))
if {checkpoint}:
    Path(arguments["-ready"]).write_text("ready\\n")
    sys.stdin.buffer.read(1)
if {payload!r} is not None:
    Path(arguments["-output"]).write_bytes({payload!r})
sys.exit({code})
"""


def identify(cpu=0, repetition=0):
    return {"Framework": "fang", "Budget": "shared", "Repetition": repetition, "Sessions": SESSIONS,
            "RequestedServerCPUs": [cpu], "RequestedClientCPUs": [cpu]}


def make_process(cpu=0):
    return {"Ticks": 1, "RSS": 2**20, "PeakRSS": 2**21, "Threads": 3, "Affinity": str(cpu)}


def make_phase(name, expected, success=None, errors=None):
    """A phase that the client observed to its end. Every operation took 100 ns."""
    process = make_process()
    success = expected if success is None else success
    latency = 100 if success else 0
    return {
        "Name": name, "Expected": expected, "Success": success, "WallSeconds": 0.5, "RPS": success * 2,
        "P50NS": latency, "P95NS": latency, "P99NS": latency, "LatencyNS": [100] * success or None, "Errors": errors,
        "ServerBefore": process, "ServerAfter": process, "ClientBefore": process, "ClientAfter": process,
        "ServerCPUSeconds": 0.5, "ClientCPUSeconds": 0.25, "CPUStatus": "measured",
        "ServerCPUFraction": 0.5, "ClientCPUFraction": 0.25, "ClientNearBudget": False,
    }


UNOBSERVED = {"RPS": 0, "P50NS": 0, "P95NS": 0, "P99NS": 0, "ServerCPUSeconds": 0, "ClientCPUSeconds": 0,
              "CPUStatus": "", "ServerCPUFraction": None, "ClientCPUFraction": None, "ClientNearBudget": None}
NOT_READ = {"Ticks": 0, "RSS": 0, "PeakRSS": 0, "Threads": 0, "Affinity": ""}
NO_PROBES = {"OriginStatus": 0, "MaximumEcho": False, "OversizeCloseCode": 0, "OversizeResult": "",
             "ReadyServer": NOT_READ, "ReadyClient": NOT_READ}
NO_SLOW_READER = {"SlowReaderFrames": 0, "SlowReaderOutcome": "", "SlowReaderHTTPNS": 0}


def make_report(cpu=0, abrupt=0, invalid=0):
    return {
        "Status": "failed" if invalid else "passed",
        "Error": "invalid shutdown frame or timeout" if invalid else "",
        "Sessions": SESSIONS, "ReadyServer": make_process(cpu), "ReadyClient": make_process(cpu),
        "Phases": [make_phase(*phase) for phase in run.phase_operations(SESSIONS).items()],
        "OriginStatus": 403, "MaximumEcho": True, "OversizeCloseCode": 1009, "OversizeResult": "1009",
        "OverflowStatus": 503 if SESSIONS == 1024 else 0, "ShutdownObserved": True, "ShutdownGoingAway": SESSIONS - abrupt - invalid,
        "ShutdownAbrupt": abrupt, "ShutdownInvalid": invalid, "ShutdownSeconds": 0.1,
        **({"SlowReaderFrames": 1, "SlowReaderOutcome": "client_write_timeout", "SlowReaderHTTPNS": 5}
           if SESSIONS == 64 else NO_SLOW_READER),
    }


def stopped_report(phases, error="failed"):
    """The report of a client that stopped before shutdown, after the given number of phases.

    Without a phase, the first probe failed. A last phase before the final one has no process observation at its end."""
    report = make_report()
    report = {**report, "Status": "failed", "Error": error, "Phases": report["Phases"][:phases] or None,
              "ShutdownObserved": False, "ShutdownGoingAway": 0, "ShutdownSeconds": 0}
    if not phases:
        report.update(NO_PROBES)
    if phases < len(run.phase_operations(SESSIONS)):
        report.update(NO_SLOW_READER)
        if phases:
            report = with_phase(report, phases - 1, **UNOBSERVED)
    return report


def with_phase(report, position, **fields):
    phases = list(report["Phases"])
    phases[position] = {**phases[position], **fields}
    return {**report, "Phases": phases}


def make_row(report=None, runner_error=None, repetition=0):
    """Build a row as `sample` does, without processes. No report means that the client wrote none."""
    row = {**identify(repetition=repetition), "ListenerSendQ": BACKLOG, "ServerExitCode": 0,
           "ClientExitCode": 1 if runner_error else 0}
    if runner_error:
        row["RunnerError"] = runner_error
    else:
        row["ShutdownWallSeconds"] = (repetition + 1) / 100
    if report is None:
        row["ReportError"] = "no client report: No such file or directory"
    else:
        row["Metrics"] = report
    return run.conclude(row)


class SmallPhases(unittest.TestCase):
    """Replace the operation counts of the long phases, so that the test reports stay small."""

    def setUp(self):
        counts = patch.multiple(run, HTTP_PROBES=2, PHASE_MESSAGES=2)
        counts.start()
        self.addCleanup(counts.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)


class ReportSizeTest(unittest.TestCase):
    def test_accepts_the_largest_report(self):
        with patch(f"{__name__}.SESSIONS", 1024):
            report = make_report()
            self.assertEqual(run.parse_report(json.dumps(report).encode(), 1024), report)


class ReportTest(SmallPhases):
    def test_accepts_every_way_the_client_stops(self):
        refused = "connection refused"
        cases = {
            "passed": make_report(), "disconnects": make_report(abrupt=4), "failed shutdown": make_report(invalid=4),
            "before the first phase": stopped_report(0),
            "wrong origin refused with another status": {**stopped_report(0), "OriginStatus": 500},
            "maximum frame not echoed": {**stopped_report(0), "OriginStatus": 403},
            "server not readable before the phases": {**stopped_report(0), "OriginStatus": 403, "MaximumEcho": True,
                                                      "OversizeResult": "abrupt"},
            "oversized frame ended abruptly": {**make_report(), "OversizeCloseCode": 0, "OversizeResult": "abrupt"},
            "all slow frames sent": {**make_report(), "SlowReaderFrames": 64, "SlowReaderOutcome": "all_frames_sent"},
            "slow reader not admitted": {**stopped_report(6), **NO_SLOW_READER},
            "some upgrades failed": with_phase(stopped_report(1), 0, **make_phase("upgrade", SESSIONS, 62, [refused] * 2)),
            "all upgrades failed": with_phase(stopped_report(1), 0, **make_phase("upgrade", SESSIONS, 0, [refused] * SESSIONS)),
            "short CPU window": with_phase(make_report(), 0, CPUStatus="insufficient_window", ServerCPUFraction=None,
                                           ClientCPUFraction=None, ClientNearBudget=None),
            "client near its budget": with_phase(make_report(), 0, ClientCPUFraction=0.9, ClientNearBudget=True),
            "process not readable before the phase": with_phase(stopped_report(3), 2, Success=0, LatencyNS=None),
            "process not readable after the phase": stopped_report(3),
            "one session stopped early": with_phase(stopped_report(4), 3, **make_phase("text", 2, 0, [refused])),
            "slow reader blocked HTTP": stopped_report(6),
        }
        for name, report in cases.items():
            with self.subTest(name):
                self.assertEqual(run.parse_report(json.dumps(report).encode(), SESSIONS), report)

    def test_accepts_the_overflow_probe(self):
        with patch(f"{__name__}.SESSIONS", 1024):
            admitted = {**with_phase(stopped_report(1), 0, **make_phase("upgrade", 1024)), "OverflowStatus": 101}
            for report in (make_report(), admitted):
                self.assertEqual(run.parse_report(json.dumps(report).encode(), 1024), report)
            for report in ({**make_report(), "OverflowStatus": 0}, {**admitted, "OverflowStatus": 503}):
                with self.assertRaisesRegex(ValueError, "overflow status"):
                    run.parse_report(json.dumps(report).encode(), 1024)

    def test_recomputes_the_latency_aggregates(self):
        # Nearest rank of 64 values: positions 32, 61 and 64.
        exact = {"LatencyNS": list(range(64, 0, -1)), "P50NS": 32, "P95NS": 61, "P99NS": 64}
        run.check_report(with_phase(make_report(), 0, **exact), SESSIONS)
        changes = [{key: exact[key] + step} for key in ("P50NS", "P95NS", "P99NS") for step in (-1, 1)]
        changes.append({"LatencyNS": list(range(65, 1, -1))})
        for change in changes:
            with self.subTest(change), self.assertRaisesRegex(ValueError, "upgrade has percentiles"):
                run.check_report(with_phase(make_report(), 0, **{**exact, **change}), SESSIONS)

    def test_rejects_values_that_contradict_each_other(self):
        valid = make_report()
        cases = {
            "failed probe": [{**valid, "OriginStatus": 200}, {**valid, "MaximumEcho": False},
                             {**valid, "OversizeCloseCode": 0, "OversizeResult": ""}, {**valid, "ReadyServer": NOT_READ},
                             {**valid, "ReadyClient": NOT_READ}, {**stopped_report(0), "MaximumEcho": True},
                             {**valid, **stopped_report(0), "OriginStatus": 403, "MaximumEcho": True, "OversizeResult": "abrupt",
                              "ReadyServer": make_process(), "ReadyClient": make_process()}],
            "oversize result": [{**valid, "OversizeCloseCode": 0}, {**valid, "OversizeResult": "abrupt"},
                                {**valid, "OversizeCloseCode": 1000}, {**valid, "OversizeResult": "closed"}],
            "overflow status": [{**valid, "OverflowStatus": 503}],
            "slow-reader result": [{**valid, **NO_SLOW_READER}, {**valid, "SlowReaderOutcome": "other"},
                                   {**valid, "SlowReaderFrames": 64}, {**valid, "SlowReaderFrames": 65},
                                   {**valid, "SlowReaderOutcome": "all_frames_sent"}, {**valid, "SlowReaderHTTPNS": 0},
                                   {**valid, "SlowReaderOutcome": ""},
                                   {**stopped_report(3), "SlowReaderFrames": 1, "SlowReaderHTTPNS": 5,
                                    "SlowReaderOutcome": "client_write_timeout"}],
            "stops after a complete phase": [with_phase(stopped_report(3), 2, **make_phase("mixed_http", 2))],
            "after an incomplete phase": [with_phase(valid, 2, **UNOBSERVED)],
            "derived values without": [with_phase(stopped_report(3), 2, RPS=1), with_phase(stopped_report(3), 2, P99NS=1),
                                       with_phase(stopped_report(3), 2, ClientNearBudget=False)],
            "has a rate": [with_phase(valid, 3, RPS=5), with_phase(valid, 3, WallSeconds=1), with_phase(valid, 3, WallSeconds=0)],
            "decreasing CPU ticks": [with_phase(valid, 3, **{f"{name}Before": {**make_process(), "Ticks": 2}})
                                     for name in ("Server", "Client")],
            "CPU fractions": [with_phase(valid, 3, ServerCPUFraction=None), with_phase(valid, 3, ServerCPUFraction=1.2),
                              with_phase(valid, 3, ClientNearBudget=True), with_phase(valid, 3, ClientCPUFraction=0.9)],
            "CPU status": [with_phase(valid, 3, CPUStatus="insufficient_window"), with_phase(valid, 3, CPUStatus="other")],
            "shutdown time": [{**valid, "ShutdownSeconds": 0}, {**stopped_report(6), "ShutdownSeconds": 1}],
        }
        for message, reports in cases.items():
            for position, report in enumerate(reports):
                with self.subTest(message, position=position), self.assertRaisesRegex(ValueError, message):
                    run.check_report(report, SESSIONS)

    def test_rejects_any_other_report(self):
        valid = make_report()
        raw = json.dumps(valid).encode()
        missing = {key: value for key, value in valid.items() if key != "ShutdownInvalid"}
        cases = {
            "empty": b"", "truncated": raw[:-20], "not UTF-8": b"\xff" + raw, "array": b"[]", "null": b"null",
            "deep": b"[" * 200_000, "two values": raw + raw, "missing field": missing, "extra field": {**valid, "Extra": 1},
            "flag as count": {**valid, "ShutdownAbrupt": False}, "negative": {**valid, "OriginStatus": -1},
            "infinite": {**valid, "ShutdownSeconds": float("inf")}, "not a number": {**valid, "ShutdownSeconds": float("nan")},
            "huge integer": {**valid, "ShutdownSeconds": 10**400}, "lone surrogate": {**valid, "OversizeResult": "\ud800"},
            "bad affinity": {**valid, "ReadyServer": {**make_process(), "Affinity": "0-"}},
            "other sessions": {**valid, "Sessions": SESSIONS + 1}, "unknown status": {**valid, "Status": "ok"},
            "failed without a failure": {**valid, "Status": "failed", "Error": "x"},
            "failure without a reason": {**stopped_report(1), "Error": ""}, "passed with a reason": {**valid, "Error": "x"},
            "passed with a failed shutdown": {**make_report(invalid=4), "Status": "passed", "Error": ""},
            "passed without shutdown": {**stopped_report(6), "Status": "passed", "Error": ""},
            "missing phase": {**valid, "Phases": valid["Phases"][:-1]}, "no phases": {**valid, "Phases": None},
            "too many phases": {**valid, "Phases": valid["Phases"] + valid["Phases"][-1:]},
            "phase is not an object": {**valid, "Phases": [1]}, "extra phase field": with_phase(valid, 0, Extra=1),
            "other phase": with_phase(valid, 3, Name="binary"), "other expected count": with_phase(valid, 3, Expected=3),
            "text latency": with_phase(valid, 3, LatencyNS=["1", "2"]), "latency count": with_phase(valid, 3, LatencyNS=[1]),
            "too many successes": with_phase(stopped_report(4), 3, Success=3, LatencyNS=[1] * 3),
            "more errors than failed operations": with_phase(stopped_report(4), 3, Errors=["EOF"]),
            "phase after an incomplete one": with_phase(stopped_report(5), 3, **make_phase("text", 2, 1, ["EOF"])),
            "shutdown after an incomplete phase": with_phase({**make_report(invalid=4), **NO_SLOW_READER}, 5,
                                                             **make_phase("ping", 2, 1, ["EOF"])),
            "uncounted shutdown": {**valid, "ShutdownGoingAway": SESSIONS - 1},
            "counts without observation": {**stopped_report(6), "ShutdownGoingAway": SESSIONS},
        }
        for name, report in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                run.parse_report(report if isinstance(report, bytes) else json.dumps(report).encode(), SESSIONS)


class SampleTest(SmallPhases):
    """Run `sample` with real processes. Only the listener observation is replaced."""

    def setUp(self):
        super().setUp()
        self.cpu = min(os.sched_getaffinity(0))
        self.identity = identify(self.cpu)
        self.server = self.script("server", SERVER)
        observation = patch.object(run, "listener_backlog", return_value=BACKLOG)
        observation.start()
        self.addCleanup(observation.stop)

    def script(self, name, text, **values):
        path = self.root / name
        path.write_text(text.format(python=sys.executable, **values))
        path.chmod(0o700)
        return path

    def execute(self, directory, payload, code=0, checkpoint=True, server=None):
        """Run one sample whose client writes `payload`, and require that its saved form can be replayed."""
        client = self.script(directory.name + "-client", CLIENT, payload=payload, code=code, checkpoint=checkpoint)
        children = []
        popen = run.subprocess.Popen

        def start(*args, **kwargs):
            child = popen(*args, **kwargs)
            children.append(child)
            return child

        with patch.object(run.subprocess, "Popen", side_effect=start):
            row = run.sample(self.identity, directory, {"fang": server or self.server, "client": client}, 100, BACKLOG)
        for child in children:
            self.assertIsNotNone(child.returncode)
            self.assertTrue(child.stdin.closed)
        self.assertEqual(run.parse_sample(run.encode(row), self.identity), row)
        return row

    def valid(self, **values):
        return json.dumps(make_report(self.cpu, **values)).encode()

    def test_malformed_reports_fail_only_their_own_sample(self):
        valid = self.valid()
        payloads = {"truncated": valid[:100], "empty": b"", "malformed": b"{}", "missing": None, "valid": valid}
        output = self.root / "output"
        with contextlib.redirect_stdout(io.StringIO()):
            entries, rows, _ = run.run_series(output, METADATA, dict.fromkeys(payloads, self.identity),
                                              lambda identity, directory: self.execute(directory, payloads[directory.name]))
        self.assertEqual([entry["Sample"] for entry in entries], list(payloads))
        for row in rows[:-1]:
            self.assertEqual((row["Status"], row["FailureCategory"]), ("failed", "report"))
            self.assertEqual(row["Error"], row["ReportError"])
            self.assertEqual((row["ServerExitCode"], row["ClientExitCode"]), (0, 0))
            self.assertNotIn("Metrics", row)
        self.assertEqual([row.get("RawReport") for row in rows], [valid[:100].decode(), "", "{}", None, None])
        self.assertEqual((output / "truncated" / "report.json").read_bytes(), valid[:100])
        self.assertEqual(rows[-1]["Status"], "passed")
        stored = json.loads((output / "valid" / "sample.json").read_bytes())
        self.assertEqual(stored["Metrics"], json.loads(valid))
        self.assertFalse((output / "valid" / "report.json").exists())

    def test_raw_evidence_is_bounded(self):
        with patch.object(run, "REPORT_LIMIT", 5000):
            row = self.execute(self.root / "large", b"\xff" * 9000)
        self.assertIn("exceeds 5000 bytes", row["ReportError"])
        self.assertEqual(row["RawReport"], "\\xff" * run.EXCERPT_LIMIT)
        self.assertEqual((self.root / "large" / "report.json").stat().st_size, 5000)

    def test_failed_shutdown_keeps_the_client_reason(self):
        row = self.execute(self.root / "shutdown", self.valid(invalid=4), code=1)
        self.assertEqual((row["Status"], row["FailureCategory"]), ("failed", "shutdown"))
        self.assertEqual(row["Error"], "invalid shutdown frame or timeout")
        self.assertEqual(row["RunnerError"], "client exited with 1")
        self.assertEqual((row["ServerExitCode"], row["ClientExitCode"]), (0, 1))
        self.assertEqual(row["Metrics"]["ShutdownInvalid"], 4)
        self.assertNotIn("ShutdownWallSeconds", row)

    def test_client_failure_before_shutdown_has_no_observation(self):
        payload = json.dumps(stopped_report(0, "upgrade status 500")).encode()
        row = self.execute(self.root / "early", payload, code=1, checkpoint=False)
        self.assertEqual((row["FailureCategory"], row["Error"]), ("client", "upgrade status 500"))
        self.assertEqual(row["RunnerError"], "client failed before shutdown checkpoint")
        self.assertFalse(row["Metrics"]["ShutdownObserved"])

    def test_malformed_report_does_not_hide_a_process_failure(self):
        row = self.execute(self.root / "exit", b"{", code=1)
        self.assertEqual((row["FailureCategory"], row["Error"]), ("runner", "client exited with 1"))
        self.assertIn("malformed client report", row["ReportError"])

    def test_server_failure_before_the_client_starts(self):
        server = self.script("early-server", "#!{python}\nraise SystemExit(3)\n")
        row = self.execute(self.root / "no-client", None, server=server)
        self.assertEqual((row["FailureCategory"], row["Error"]), ("runner", "server exited before ready: 3"))
        self.assertNotIn("ClientExitCode", row)

    def test_server_failure_is_reported_after_a_passed_client(self):
        server = self.script("failing-server", SERVER + "sys.exit(3)\n")
        row = self.execute(self.root / "failed-server", self.valid(), server=server)
        self.assertEqual((row["Status"], row["FailureCategory"], row["Error"]), ("failed", "runner", "server exited with 3"))
        self.assertEqual(row["Metrics"]["ShutdownGoingAway"], SESSIONS)

    def test_changed_affinity_fails(self):
        row = self.execute(self.root / "affinity", json.dumps(make_report(self.cpu + 1)).encode())
        self.assertEqual((row["Status"], row["Error"]), ("failed", "server affinity changed"))


class LifecycleTest(SmallPhases):
    def cells(self, *rows):
        """Return the lifecycle cells of the matched arm, after its budget, sessions and server."""
        lifecycle = run.summarize(list(rows), METADATA).split("## Lifecycle")[1]
        line, = (line for line in lifecycle.splitlines() if line.startswith(f"| shared | {SESSIONS} | fang |"))
        return [cell.strip() for cell in line.strip("|").split("|")][3:]

    def test_failed_shutdown_counts_but_gives_no_stop_time(self):
        rows = [make_row(make_report(), repetition=0), make_row(make_report(), repetition=1),
                make_row(make_report(invalid=4), "client exited with 1", 2)]
        self.assertEqual(self.cells(*rows), ["3", "0", "3", "188", "0", "4", "2", "15.00"])
        self.assertIn("- Failed (shutdown) fang / shared / 64 / repetition 2: invalid shutdown frame or timeout",
                      run.summarize(rows, METADATA))

    def test_all_failed(self):
        rows = [make_row(make_report(invalid=SESSIONS), "client exited with 1", n) for n in range(3)]
        self.assertEqual(self.cells(*rows), ["3", "0", "3", "0", "0", "192", "0", "n/a"])

    def test_unknown_shutdown_is_not_zero(self):
        rows = [make_row(stopped_report(0), "client failed before shutdown checkpoint"), make_row()]
        self.assertEqual(self.cells(*rows), ["2", "1", "0", "n/a", "n/a", "n/a", "0", "n/a"])

    def test_disconnects_stay_separate(self):
        self.assertEqual(self.cells(make_row(make_report(abrupt=4))), ["1", "0", "1", "60", "4", "0", "1", "10.00"])

    def test_failed_samples_have_no_phase_values(self):
        summary = run.summarize([make_row(make_report(invalid=4), "client exited with 1")], METADATA)
        self.assertIn(f"| shared | {SESSIONS} | fang | text | 0 | n/a |", summary)


class SeriesTest(SmallPhases):
    """Interrupt a series of successes and failures at every step and resume it."""

    def setUp(self):
        super().setUp()
        self.output = self.root / "output"
        self.rows = {
            "first": make_row(make_report()),
            "second": make_row(make_report(invalid=4), "client exited with 1", 1),
            "third": make_row(None, "client did not terminate", 2),
            "fourth": make_row(make_report(), repetition=3),
        }
        self.schedule = {name: identify(repetition=position) for position, name in enumerate(self.rows)}

    def run_series(self, stop_in=None, resume=False):
        executed = []

        def execute(identity, directory):
            row = self.rows[directory.name]
            self.assertEqual(identity, self.schedule[directory.name])
            directory.mkdir()
            if "Metrics" in row:
                (directory / "report.json").write_text(json.dumps(row["Metrics"]) + "\n")
            if directory.name == stop_in:
                raise KeyboardInterrupt
            executed.append(directory.name)
            return row

        with contextlib.redirect_stdout(io.StringIO()):
            entries, rows, replayed = run.run_series(self.output, METADATA, self.schedule, execute, resume)
        return entries, rows, replayed, executed

    def interrupt(self, name):
        with self.assertRaises(KeyboardInterrupt):
            self.run_series(stop_in=name)

    def interrupt_before_index(self, name):
        """Stop after the sample is saved and its report is removed, but before it has an index entry."""
        def append(output, value, original=run.append_index):
            if value.get("Sample") == name:
                raise KeyboardInterrupt
            original(output, value)

        with patch.object(run, "append_index", append), self.assertRaises(KeyboardInterrupt):
            self.run_series()

    def assert_resumes(self, replayed):
        """Resume, require the number of replayed samples, and require complete outputs of the original rows."""
        entries, rows, actual, executed = self.run_series(resume=True)
        self.assertEqual((actual, executed), (replayed, list(self.rows)[replayed:]))
        self.assertEqual(rows, [run.summary_row(row) for row in self.rows.values()])
        summary = run.write_outputs(self.output, METADATA, entries, rows)
        self.assertEqual((self.output / "comparison.md").read_text(), summary)
        result = json.loads((self.output / "results.json").read_bytes())
        self.assertEqual(result["samples"], list(self.rows.values()))
        self.assertEqual(result["metadata"], json.loads(json.dumps(METADATA)))
        index = [json.loads(line) for line in (self.output / run.INDEX).read_bytes().splitlines()[1:]]
        self.assertEqual(index, entries)
        left = [path for path in self.output.rglob("*") if path.name == "report.json" or path.name.endswith(".partial")]
        self.assertEqual(left, [])

    def contents(self):
        return {path: path.read_bytes() if path.is_file() else None for path in self.output.rglob("*")}

    def assert_refused(self, message, schedule=None, metadata=METADATA):
        """Require that resuming fails and leaves every file and directory as it was."""
        before = self.contents()
        with self.assertRaisesRegex(ValueError, message):
            run.resume_series(self.output, metadata, schedule or self.schedule)
        self.assertEqual(self.contents(), before)

    def restore_report(self, name):
        """Put back the report that `commit_sample` removed, as if it had been interrupted before that."""
        (self.output / name / "report.json").write_text(json.dumps(self.rows[name]["Metrics"]) + "\n")

    def leave_every_remainder(self):
        """Leave all that resuming cleans up beside saved samples: two reports, a cut index entry and no second entry."""
        self.interrupt_before_index("second")
        self.restore_report("first")
        self.restore_report("second")
        with (self.output / run.INDEX).open("ab") as index:
            index.write(b'{"Sample":"sec')

    def test_interruption_in_any_sample_keeps_all_completed_rows(self):
        for completed, name in enumerate(self.rows):
            with self.subTest(name):
                self.output = self.root / name
                self.interrupt(name)
                self.assert_resumes(completed)

    def test_interruption_before_the_sample_is_saved(self):
        def replace(path, target):
            raise KeyboardInterrupt

        with patch.object(Path, "replace", replace), self.assertRaises(KeyboardInterrupt):
            self.run_series()
        self.assertTrue((self.output / "first" / "sample.json.partial").exists())
        self.assert_resumes(0)

    def test_interruption_before_the_report_is_removed(self):
        def unlink(path, missing_ok=False):
            raise KeyboardInterrupt

        with patch.object(Path, "unlink", unlink), self.assertRaises(KeyboardInterrupt):
            self.run_series()
        self.assertTrue((self.output / "first" / "sample.json").exists())
        self.assertTrue((self.output / "first" / "report.json").exists())
        self.assert_resumes(1)

    def test_interruption_before_the_index_entry(self):
        for position, name in enumerate(self.rows):
            with self.subTest(name):
                self.output = self.root / name
                self.interrupt_before_index(name)
                self.assert_resumes(position + 1)

    def test_interruption_inside_the_index_entry(self):
        self.interrupt("second")
        index = self.output / run.INDEX
        index.write_bytes(index.read_bytes()[:-10])
        (self.output / "second" / "report.json").unlink()
        (self.output / "second").rmdir()
        self.assert_resumes(1)

    def test_interruption_of_the_final_files(self):
        for name in ("results.json", "comparison.md"):
            with self.subTest(name):
                self.output = self.root / name
                entries, rows, _, _ = self.run_series()

                def replace(path, target, original=Path.replace):
                    if target.name == name:
                        raise KeyboardInterrupt
                    return original(path, target)

                with patch.object(Path, "replace", replace), self.assertRaises(KeyboardInterrupt):
                    run.write_outputs(self.output, METADATA, entries, rows)
                self.assertFalse((self.output / name).exists())
                self.assert_resumes(4)

    def test_resume_refuses_a_changed_series(self):
        self.interrupt("third")
        self.assert_refused("different metadata", metadata={**METADATA, "commit": "b" * 40})
        self.assert_refused("different sample order", dict(reversed(self.schedule.items())))
        self.assert_refused("first: not the scheduled sample", {**self.schedule, "first": identify(repetition=5)})

    def test_resume_refuses_a_tampered_index_row(self):
        self.interrupt("third")
        index = self.output / run.INDEX
        header, first, second = index.read_bytes().splitlines()
        entry = json.loads(first)
        cases = {
            "exactly the expected fields": {**entry, "Row": {"Status": "passed"}},
            "different sample order": {**entry, "Sample": "second"},
            "differs from its index entry": {**entry, "SHA256": json.loads(second)["SHA256"]},
            "first/sample.json differs": {**entry, "Bytes": entry["Bytes"] + 1},
        }
        for message, changed in cases.items():
            with self.subTest(message):
                index.write_bytes(b"\n".join((header, run.encode(changed), second, b"")))
                self.assert_refused(message)

    def test_resume_refuses_a_tampered_sample(self):
        self.interrupt("third")
        member = self.output / "first" / "sample.json"
        member.write_bytes(member.read_bytes().replace(b"[100,100]", b"[100,101]", 1))
        self.assert_refused("differs from its index entry")

    def test_resume_refuses_a_wrong_orphan(self):
        first, second = self.rows["first"], self.rows["second"]
        without_time = {key: value for key, value in first.items() if key != "ShutdownWallSeconds"}
        cases = {
            "another sample": (first, "not the scheduled sample"),
            "not an object": ([], "not the scheduled sample"),
            "changed outcome": ({**second, "Status": "passed"}, "outcome does not follow"),
            "changed reason": ({**second, "Error": "other"}, "outcome does not follow"),
            "extra field": ({**second, "Extra": 1}, "outcome does not follow"),
            "changed counts": ({**second, "Metrics": {**second["Metrics"], "ShutdownInvalid": 3}}, "each observed shutdown once"),
            "no stop time": ({**without_time, "Repetition": 1}, "incomplete evidence"),
        }
        for position, (name, (row, message)) in enumerate(cases.items()):
            with self.subTest(name):
                self.output = self.root / str(position)
                self.interrupt_before_index("second")
                (self.output / "second" / "sample.json").write_bytes(run.encode(row))
                self.assert_refused("second: .*" + message)

    def test_resume_keeps_a_report_that_differs_from_the_saved_one(self):
        self.interrupt_before_index("second")
        report = self.output / "second" / "report.json"
        report.write_text(json.dumps(make_report(invalid=5)))
        self.assert_refused("second: report.json differs")
        self.assertTrue(report.exists())

    def test_resume_checks_every_sample_before_it_changes_anything(self):
        self.leave_every_remainder()
        saved = self.output / "second" / "sample.json"
        raw = saved.read_bytes()
        saved.write_bytes(run.encode({**self.rows["second"], "Error": "other"}))
        self.assert_refused("second: .*outcome does not follow")
        saved.write_bytes(raw)
        report = self.output / "second" / "report.json"
        report.write_text(json.dumps(make_report(invalid=5)))
        self.assert_refused("second: report.json differs")
        self.restore_report("second")
        (self.output / "fourth").mkdir()
        self.assert_refused("fourth: .*cannot have reached")
        (self.output / "fourth").rmdir()
        self.assert_resumes(2)

    def test_resume_can_be_interrupted_at_every_change(self):
        def stop_at(call, original, partly=None):
            """Return `original` that is interrupted at the given call, after an optional part of its work."""
            calls = []

            def changed(*args, **kwargs):
                calls.append(args)
                if len(calls) == call:
                    if partly:
                        partly(*args)
                    raise KeyboardInterrupt
                return original(*args, **kwargs)
            return changed

        def append_part(output, value):
            with (output / run.INDEX).open("ab") as index:
                index.write(run.encode(value)[:20])

        cases = {
            "first report": (Path, "unlink", 1, None), "second report": (Path, "unlink", 2, None),
            "index cut": (run.os, "truncate", 1, None), "index entry": (run, "append_index", 1, None),
            "part of the index entry": (run, "append_index", 1, append_part),
        }
        for name, (owner, attribute, call, partly) in cases.items():
            with self.subTest(name):
                self.output = self.root / name
                self.leave_every_remainder()
                changed = stop_at(call, getattr(owner, attribute), partly)
                with patch.object(owner, attribute, changed), self.assertRaises(KeyboardInterrupt):
                    run.resume_series(self.output, METADATA, self.schedule)
                self.assert_resumes(2)

    def test_resume_can_be_interrupted_while_it_discards_a_sample(self):
        self.interrupt("second")

        def remove_part(directory):
            (directory / "report.json").unlink()
            raise KeyboardInterrupt

        with patch.object(run.shutil, "rmtree", remove_part), self.assertRaises(KeyboardInterrupt):
            run.resume_series(self.output, METADATA, self.schedule)
        self.assert_resumes(1)

    def test_changed_sample_leaves_no_final_file(self):
        entries, rows, _, _ = self.run_series()
        (self.output / "second" / "sample.json").write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "second/sample.json differs"):
            run.write_outputs(self.output, METADATA, entries, rows)
        self.assertFalse((self.output / "results.json").exists())

    def test_latencies_are_serialized_once(self):
        encoded = []

        def encode(value, original=run.encode):
            encoded.append(original(value))
            return encoded[-1]

        with patch.object(run, "encode", encode):
            entries, rows, _, _ = self.run_series()
            run.write_outputs(self.output, METADATA, entries, rows)
        self.assertEqual(sum(b'"LatencyNS"' in raw for raw in encoded), sum("Metrics" in row for row in self.rows.values()))
        members = sum(entry["Bytes"] for entry in entries)
        framing = len(b'{"metadata":' + run.encode(METADATA) + b',"samples":[' + b"," * (len(entries) - 1) + b"]}\n")
        self.assertEqual((self.output / "results.json").stat().st_size, members + framing)


if __name__ == "__main__":
    unittest.main()

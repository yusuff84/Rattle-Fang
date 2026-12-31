"""Controls for the Callgrind collector and report. They need neither Valgrind nor a Fang server."""
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import callgrind_collect as collector
import callgrind_report as report

EVENTS = "Ir Dr Dw I1mr D1mr D1mw ILmr DLmr DLmw Bc Bcm Bi Bim"
HEAD = f"""# callgrind format
version: 1
creator: callgrind-3.22.0
pid: 424242424
cmd:  ./loader ./server server
part: 1

desc: I1 cache: 32768 B, 64 B, 8-way associative
desc: D1 cache: 32768 B, 64 B, 8-way associative
desc: LL cache: 33554432 B, 64 B, 16-way associative

desc: Timerange: Basic block 0 - 99
desc: Trigger: Program termination

positions: instr line
events: {EVENTS}
"""
TEXT_START, TEXT_BYTES = 0x1000, 0x400


def profile(requests, sweeps=7, extra="", extra_instructions=0):
    """`work` calls `accept` for each request, and `sweep` by time. `accept` executes instructions and nothing else."""
    body = f"""
ob=(1) /home/someone/private/loader
fl=(1) ???
fn=(1) main
0x9000 0 50 3
cob=(2) /home/someone/private/server
cfi=(1)
cfn=(2) fang::work
calls=1 0x1000 0
+4 0 999999

ob=(2)
fl=(1)
fn=(2)
0x1000 0 {requests} 0 0 1
cfn=(3) fang::accept#aa11
calls={requests} 0x1100 0
+4 0 {30 * requests}
cfn=(4) sweep
calls={sweeps} 0x1200 0
* 0 {1000 * sweeps}
+4 * {requests} {requests}

fn=(3)
0x1100 0 {28 * requests}
+64 0 {2 * requests}

fn=(4)
0x1200 0 {1000 * sweeps} 5
{extra}"""
    instructions = 50 + 32 * requests + 1000 * sweeps + extra_instructions
    totals = f"{instructions} {3 + requests + 5} 0 1"
    # Real profiles have a slightly larger summary than their rows and totals.
    summary = totals.replace(str(instructions), str(instructions + 18), 1)
    return f"{HEAD}summary: {summary}\n\n{body}\ntotals: {totals}\n"


def valgrind_log(text):
    """The end of the log that belongs to a profile."""
    return f"==424242424== Events    : {EVENTS}\n==424242424== Collected : {text.rpartition('totals: ')[2]}==424242424==\n"


def image(symbols=((0x1000, 0x40), (0x1100, 0x80), (0x1200, 0x40))):
    """A static ET_DYN image with one executable segment and sized function symbols."""
    names = b"\0name\0"
    table = b"\0" * 24 + b"".join(struct.pack("<IBBHQQ", 1, 2, 0, 1, start, size) for start, size in symbols)
    table_at = TEXT_START + TEXT_BYTES
    names_at = table_at + len(table)
    sections_at = names_at + len(names)
    header = struct.pack("<16sHHIQQQIHHHHHH", b"\x7fELF\x02\x01\x01" + b"\0" * 9, 3, 62, 1, TEXT_START, 64, sections_at,
                         0, 64, 56, 2, 64, 4, 3)
    loads = (struct.pack("<IIQQQQQQ", 1, 4, 0, 0, 0, 0x200, 0x200, 0x1000)
             + struct.pack("<IIQQQQQQ", 1, 5, TEXT_START, TEXT_START, TEXT_START, TEXT_BYTES, TEXT_BYTES, 0x1000))
    sections = (b"\0" * 64 + struct.pack("<IIQQQQIIQQ", 1, 1, 6, TEXT_START, TEXT_START, TEXT_BYTES, 0, 0, 16, 0)
                + struct.pack("<IIQQQQIIQQ", 1, 2, 0, 0, table_at, len(table), 3, 1, 8, 24)
                + struct.pack("<IIQQQQIIQQ", 1, 3, 0, 0, names_at, len(names), 0, 0, 1, 0))
    return (header + loads).ljust(TEXT_START, b"\0") + b"\x90" * TEXT_BYTES + table + names + sections


def collection(directory, low=100, high=300, repetitions=3, server=None, make=None, **changes):
    """Write a collection as the collector does."""
    directory.mkdir()
    make = make or (lambda requests, repetition: profile(requests, sweeps=7 + repetition * (requests == high)))
    files = {"server": image() if server is None else server, "loader": b"loader", "request": b"GET / HTTP/1.1\r\n\r\n"}
    for requests in (low, high):
        for repetition in range(repetitions):
            name, text = report.profile_name(requests, repetition), make(requests, repetition)
            files.update({name: text.encode(), report.log_name(name): valgrind_log(text).encode()})
    for name, data in files.items():
        (directory / name).write_bytes(data)
    receipt = {"schema_version": 1, "status": "complete", "reason": None, "workload": "fast", "low": low, "high": high,
               "repetitions": repetitions, "requests_per_connection": 100,
               "response": {"status": 200, "body_bytes": 4, "body_sha256": "a" * 64},
               "valgrind": "valgrind-3.22.0", "options": list(collector.OPTIONS),
               "sha256": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}, **changes}
    (directory / report.COLLECTION).write_text(json.dumps(receipt))
    return directory


class Temporary(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def rows(self, built):
        return {row["name"]: row for row in built["functions"]}


class Parsing(unittest.TestCase):
    def test_rows_with_zero_cells_keep_their_instructions(self):
        parsed = report.parse_profile(profile(10))
        accept = report.Function("server", "fang::accept#aa11")
        # The row has no cell besides Ir. A reader of formatted tables lost such rows.
        self.assertEqual(parsed.costs[accept], [300] + [0] * 12)
        self.assertEqual(sum(row[0] for row in parsed.costs.values()), parsed.totals[0])
        explicit = profile(10).replace("+64 0 20\n", "+64 0 20 0 0 0 0 0 0 0 0 0 0 0 0\n")
        self.assertEqual(report.parse_profile(explicit), parsed)

    def test_positions_objects_and_calls_follow_the_format(self):
        parsed = report.parse_profile(profile(10))
        work, accept = report.Function("server", "fang::work"), report.Function("server", "fang::accept#aa11")
        self.assertEqual(parsed.addresses[work], {0x1000: 10, 0x1008: 10})
        self.assertEqual(parsed.addresses[accept], {0x1100: 280, 0x1140: 20})
        self.assertEqual(parsed.calls[report.Function("loader", "main"), work], 1)
        self.assertEqual(parsed.calls[work, accept], 10)
        self.assertEqual(parsed.cache["LL"], "33554432 B, 64 B, 16-way associative")

    def test_levels_of_recursion_are_one_function(self):
        extra = "\nfn=(9) fang::accept#aa11'2\n0x1100 0 5\n"
        parsed = report.parse_profile(profile(10, extra=extra, extra_instructions=5))
        self.assertEqual(parsed.costs[report.Function("server", "fang::accept#aa11")][0], 305)

    def test_names_never_carry_addresses_or_paths(self):
        self.assertEqual(report.safe_name("0x00000000004011d0"), report.UNRESOLVED)
        self.assertEqual(report.safe_name("???"), report.UNRESOLVED)
        for name in ("/home/someone/x", "a|b", "a`b", "x" * 241, "caf\u00e9"):
            self.assertRegex(report.safe_name(name), r"^\[redacted-[0-9a-f]{12}\]$")
        self.assertNotEqual(report.safe_name("/a"), report.safe_name("/b"))
        self.assertEqual(report.object_role("/usr/lib/libc.so.6"), "other")

    def test_malformed_and_incomplete_profiles_are_refused(self):
        good = profile(10)
        report.parse_profile(good)
        cases = {
            "empty": "", "other text": "hello\n", "header only": HEAD,
            "no totals": good[:good.index("totals:")],
            "truncated row": good.replace("+64 0 20\n", ""),
            "repeated row": good.replace("+64 0 20\n", "+64 0 20\n* 0 20\n"),
            "changed cell": good.replace("0x1100 0 280\n", "0x1100 0 281\n"),
            "different totals": good.replace("totals: ", "totals: 1"),
            "too many cells": good.replace("+64 0 20\n", "+64 0 20" + " 0" * 13 + "\n"),
            "negative count": good.replace("+64 0 20\n", "+64 0 -20\n"),
            "text count": good.replace("+64 0 20\n", "+64 0 x\n"),
            "unavailable count": good.replace("+64 0 20\n", "+64 0 .\n"),
            "missing position": good.replace("+64 0 20\n", "+64\n"),
            "negative address": good.replace("+64 0 20\n", "-99999 0 20\n"),
            "undefined name": good.replace("fn=(3)\n0x1100", "fn=(33)\n0x1100"),
            "redefined name": good.replace("fn=(3)\n0x1100", "fn=(3) other\n0x1100"),
            "uncompressed name": good.replace("fn=(3)\n0x1100", "fn=other\n0x1100"),
            "call without cost": good.replace("calls=10 0x1100 0\n+4 0 300\n", "calls=10 0x1100 0\n"),
            "call without callee": good.replace("cfn=(3) fang::accept#aa11\n", ""),
            "unknown line": good.replace("+64 0 20\n", "+64 0 20\njump=3 0x1100 0\n"),
            "unknown event": good.replace("events: Ir Dr", "events: Ir Xx"),
            "no instruction count": good.replace("events: Ir Dr", "events: Dr Ir"),
            "line positions only": good.replace("positions: instr line", "positions: line"),
            "part of several": good.replace("part: 1", "part: 2"),
            "two parts": good + good,
            "data after totals": good + "fn=(3)\n",
        }
        for name, text in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                self.assertNotEqual(text, good)
                report.parse_profile(text)

    def test_the_number_of_functions_and_calls_is_bounded(self):
        for limit in ("MAX_FUNCTIONS", "MAX_CALL_PAIRS"):
            with self.subTest(limit), patch.object(report, limit, 1), self.assertRaisesRegex(ValueError, "bound"):
                report.parse_profile(profile(10))


class Report(Temporary):
    def test_growth_covers_every_instruction_and_separates_periodic_work(self):
        built = report.build(collection(self.root / "c"))
        rows = self.rows(built)
        self.assertEqual(built["additional_requests"], 200)
        self.assertEqual(rows["fang::accept#aa11"]["growth"]["Ir"], [6000] * 3)
        self.assertEqual(rows["fang::accept#aa11"]["calls"], [200] * 3)
        self.assertEqual(rows["fang::accept#aa11"]["code_lines"], [2] * 3)
        self.assertTrue(rows["fang::accept#aa11"]["per_request"] and rows["fang::work"]["per_request"])
        self.assertFalse(rows["sweep"]["per_request"])
        self.assertEqual(rows["sweep"]["growth"]["Ir"], [0, 1000, 2000])
        totals = built["totals"]
        self.assertEqual(totals["growth"]["Ir"], [6400, 7400, 8400])
        self.assertEqual(totals["per_request_function_instructions"], [6400] * 3)
        self.assertEqual(totals["other_function_instructions"], [0, 1000, 2000])
        self.assertEqual(totals["per_request_function_code_lines"], [3] * 3)
        for event in built["events"]["counted"] + built["events"]["modeled"]:
            for index in range(3):
                self.assertEqual(sum(row["growth"][event][index] for row in built["functions"]), totals["growth"][event][index])

    def test_zero_and_unavailable_are_different(self):
        built = report.build(collection(self.root / "all"))
        self.assertEqual(self.rows(built)["fang::accept#aa11"]["growth"]["D1mr"], [0] * 3)
        self.assertNotIn("D1mr", built["unavailable"])
        self.assertEqual(self.rows(built)["main"]["growth"]["Ir"], [0] * 3)

        def instructions_only(requests, _):
            # Without the simulation Callgrind has one event and no cache description.
            text = "\n".join(line for line in profile(requests).splitlines() if " cache: " not in line)
            text = text.replace(EVENTS, "Ir").replace("0x9000 0 50 3", "0x9000 0 50").replace(f"{1000 * 7} 5", f"{1000 * 7}")
            text = text.replace(f"{requests} 0 0 1\n", f"{requests}\n").replace(f"* {requests} {requests}", f"* {requests}")
            total = 50 + 32 * requests + 7000
            for instructions in (total, total + 18):
                text = text.replace(f"{instructions} {8 + requests} 0 1", str(instructions))
            return text + "\n"

        built = report.build(collection(self.root / "ir", make=instructions_only))
        self.assertEqual(built["unavailable"]["D1mr"], "not collected")
        self.assertNotIn("D1mr", built["totals"]["growth"])
        self.assertIsNone(built["tool"]["simulated_cache"])
        self.assertIn("Simulated cache: unavailable", report.summary(built))

    def test_a_function_that_only_one_profile_observed_counts_from_zero(self):
        def make(requests, _):
            return profile(requests, extra="\nfn=(8) late\n0x1300 0 400\n" if requests == 300 else "",
                           extra_instructions=400 if requests == 300 else 0)

        row = self.rows(report.build(collection(self.root / "c", make=make)))["late"]
        self.assertEqual(row["growth"]["Ir"], [400] * 3)
        self.assertEqual((row["calls"], row["code_lines"], row["observed_code_lines"]), ([0] * 3, [1] * 3, 1))

    def test_growth_can_be_negative(self):
        built = report.build(collection(self.root / "c", make=lambda requests, _: profile(requests, 9 if requests == 100 else 2)))
        self.assertEqual(self.rows(built)["sweep"]["growth"]["Ir"], [-7000] * 3)

    def test_the_summary_rounds_only_for_display(self):
        self.assertEqual([report.rate(value, 2000) for value in (-1, 0, 1, 2469135)], ["0.00", "0.00", "0.00", "1,234.57"])
        self.assertEqual([report.rate(value, 200, "+") for value in (-300, 300)], ["-1.50", "+1.50"])

    def test_server_addresses_bind_to_the_image(self):
        built = report.build(collection(self.root / "c"))
        rows = self.rows(built)
        self.assertEqual([rows[name]["symbol_range_groups"] for name in ("fang::work", "fang::accept#aa11", "sweep", "main")],
                         [[0], [1], [2], None])
        self.assertEqual(built["layout"], {"status": "measured", "server_addresses_without_symbol_range": 0})
        overlapping = ((0x1000, 0x300), (0x1100, 0x40), (0x1200, 0x40))
        rows = self.rows(report.build(collection(self.root / "o", server=image(overlapping))))
        self.assertEqual(rows["fang::accept#aa11"]["symbol_range_groups"], [0, 1])
        built = report.build(collection(self.root / "s", server=image(((0x1000, 0x40), (0x1100, 0x40)))))
        self.assertEqual(built["layout"]["server_addresses_without_symbol_range"], 2)
        with self.assertRaisesRegex(ValueError, "outside the server image"):
            report.build(collection(self.root / "f", make=lambda requests, _: profile(requests).replace("0x1200 0 7", "0x8200 0 7")))
        built = report.build(collection(self.root / "u", server=b"not an ELF file"))
        self.assertEqual(built["layout"]["status"], "unavailable")
        self.assertIsNone(self.rows(built)["sweep"]["symbol_range_groups"])

    def test_reports_do_not_export_paths_addresses_or_process_data(self):
        built = report.build(collection(self.root / "c"))
        for text in (json.dumps(built), report.summary(built)):
            for private in ("/home", "someone", "424242424", "0x1", str(self.root)):
                self.assertNotIn(private, text)

    def test_missing_changed_and_malformed_collections_are_refused(self):
        directory = collection(self.root / "missing")
        (directory / "300-1.callgrind").unlink()
        with self.assertRaises(OSError):
            report.build(directory)
        for name in ("server", "loader", "request", "100-2.callgrind", "100-2.log"):
            directory = collection(self.root / f"changed-{name}")
            with (directory / name).open("ab") as stream:
                stream.write(b"\n")
            with self.subTest(name), self.assertRaisesRegex(ValueError, "differs from its receipt"):
                report.build(directory)
        for index, change in enumerate(({"schema_version": 2}, {"schema_version": True}, {"status": "partial"}, {"low": 300},
                                        {"high": "300"}, {"repetitions": 2}, {"repetitions": 0}, {"sha256": {}},
                                        {"requests_per_connection": None}, {"options": None}, {"valgrind": None}, {"response": None})):
            directory = collection(self.root / f"receipt-{index}")
            receipt = json.loads((directory / report.COLLECTION).read_text())
            (directory / report.COLLECTION).write_text(json.dumps({**receipt, **change}))
            with self.subTest(change), self.assertRaises(ValueError):
                report.build(directory)
        with self.assertRaisesRegex(ValueError, "different settings"):
            report.build(collection(self.root / "cache", make=lambda requests, repetition: profile(requests).replace(
                "LL cache: 33554432", f"LL cache: {33554432 + repetition}")))
        with patch.object(report, "MAX_PROFILE_BYTES", 100), self.assertRaisesRegex(ValueError, "bound"):
            report.build(collection(self.root / "large"))

    def test_the_counters_of_the_log_must_match_the_profile(self):
        parsed = report.parse_profile(profile(10))
        log = valgrind_log(profile(10))
        report.check_collected(log, parsed)
        for changed in ("", log + log, log.replace("Collected : ", "Collected : 1"), valgrind_log(profile(11))):
            with self.subTest(changed), self.assertRaisesRegex(ValueError, "different totals"):
                report.check_collected(changed, parsed)

    def test_a_refusal_to_run_is_unavailable_and_not_zero(self):
        directory = self.root / "refused"
        directory.mkdir()
        (directory / report.COLLECTION).write_text(json.dumps(
            {"schema_version": 1, "status": "unavailable", "reason": "valgrind is not installed or does not run"}))
        built = report.build(directory)
        self.assertEqual((built["status"], built["totals"], built["functions"]), ("unavailable", None, None))
        self.assertIn("This is not a count of zero", report.summary(built))
        complete = report.build(collection(self.root / "c"))
        for pair in ((built, complete), (complete, built)):
            self.assertEqual(report.compare(*pair)["status"], "unavailable")
            self.assertIn("not a count of zero", report.comparison_summary(report.compare(*pair)))

    def test_the_command_writes_new_bounded_reports_only(self):
        source = collection(self.root / "c")
        command = [sys.executable, "-I", str(HERE / "callgrind_report.py")]
        for arguments, name in ((["report", source], "callgrind-report"), (["compare", source, source], "callgrind-comparison")):
            output = self.root / name
            run = [*command, *map(str, arguments), "--output", str(output)]
            self.assertEqual(subprocess.run(run, capture_output=True).returncode, 0)
            self.assertEqual({path.name for path in output.iterdir()}, {name + ".json", name + ".md"})
            self.assertEqual(json.loads((output / f"{name}.json").read_text())["schema_version"], 1)
            self.assertEqual(subprocess.run(run, capture_output=True).returncode, 1)
        (source / "300-0.callgrind").write_text("broken")
        output = self.root / "none"
        failed = subprocess.run([*command, "report", str(source), "--output", str(output)], capture_output=True, text=True)
        self.assertEqual((failed.returncode, output.exists()), (1, False))
        self.assertNotIn("Traceback", failed.stderr)
        with patch.object(report, "MAX_REPORT_BYTES", 10), self.assertRaisesRegex(ValueError, "bound"):
            report.write_report(self.root / "bounded", "x", {"a": "b" * 20}, "")


class Comparison(Temporary):
    def test_two_images_are_compared_before_rounding(self):
        baseline = report.build(collection(self.root / "a"))

        def slower(requests, _):
            text = profile(requests, extra=f"\nfn=(8) fang::added\n0x1300 0 {requests}\n", extra_instructions=requests)
            return text.replace("accept#aa11", "accept#bb22")

        candidate = report.build(collection(self.root / "b", server=image() + b"\0", make=slower))
        result = report.compare(baseline, candidate)
        rows = self.rows(result)
        self.assertFalse(result["same_server_image"])
        # The hash of a generic instance is not a change.
        self.assertEqual(rows["fang::accept"]["growth"]["Ir"]["change"], 0)
        self.assertEqual(rows["fang::accept"]["observed"], {"baseline": True, "candidate": True})
        added = rows["fang::added"]
        self.assertEqual(added["observed"], {"baseline": False, "candidate": True})
        self.assertEqual(added["growth"]["Ir"]["baseline"], {"median": 0, "minimum": 0, "maximum": 0})
        self.assertEqual((added["growth"]["Ir"]["change"], added["growth"]["Ir"]["ranges_overlap"]), (200, False))
        self.assertEqual(result["totals"]["Ir"]["change"], 6600 - 7400)
        self.assertIn("(not observed in the baseline)", report.comparison_summary(result))

    def test_one_image_twice_shows_only_variation(self):
        first = report.build(collection(self.root / "a"))
        second = report.build(collection(self.root / "b", make=lambda requests, _: profile(requests, 7 + (requests == 300))))
        result = report.compare(first, second)
        self.assertTrue(result["same_server_image"] and result["totals"]["Ir"]["ranges_overlap"])
        self.assertIn("variation of the measurement", report.comparison_summary(result))

    def test_different_settings_are_not_comparable(self):
        baseline = report.build(collection(self.root / "a"))
        for index, change in enumerate(({"high": 400}, {"repetitions": 2}, {"valgrind": "valgrind-3.23.0"},
                                        {"options": ["--tool=callgrind"]}, {"requests_per_connection": 50})):
            sizes = {key: change.pop(key) for key in ("high", "repetitions") if key in change}
            other = report.build(collection(self.root / f"b{index}", **sizes, **change))
            with self.subTest(index), self.assertRaisesRegex(ValueError, "not comparable"):
                report.compare(baseline, other)


SERVER = '''
import socket, sys, threading
listener = socket.create_server(("127.0.0.1", 0))
print("READY", listener.getsockname()[1], flush=True)
def serve():
    served = 0
    while True:
        connection, _ = listener.accept()
        with connection, connection.makefile("rb") as stream:
            while line := stream.readline():
                while stream.readline() != b"\\r\\n": pass
                served += 1
                connection.sendall(ANSWER)
threading.Thread(target=serve, daemon=True).start()
sys.stdin.read()
sys.exit(CODE)
'''
OK = b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nfast"


class Collection(Temporary):
    def collect(self, answer=repr(OK), code=0, server=SERVER, write_profile=True):
        """Run the collector with a small Python server in place of Valgrind."""
        script = self.root / "server.py"
        script.write_text(server.replace("ANSWER", answer).replace("CODE", str(code)))
        popen = subprocess.Popen

        def start(command, **options):
            self.commands.append(command)
            name = command[len(collector.OPTIONS) + 1].partition("=")[2]
            if write_profile:
                text = profile(int(name.split("-")[0]))
                (options["cwd"] / name).write_text(text)
                options["stderr"].write(valgrind_log(text).encode())
                options["stderr"].flush()
            return popen([sys.executable, "-I", str(script)], **options)

        self.commands = []
        directory = self.root / "out"
        directory.mkdir()
        for name in ("server", "loader", "request"):
            (directory / name).write_bytes(image() if name == "server" else name.encode())
        request = b"GET /fast HTTP/1.1\r\nHost: localhost\r\n\r\n"
        with patch.object(collector.subprocess, "Popen", start), \
                patch.object(collector, "valgrind_version", return_value="valgrind-3.22.0"):
            receipt = collector.collect(directory, "fast", request, 200, 5, 205, 2)
        (directory / report.COLLECTION).write_text(json.dumps(receipt))
        return directory, receipt

    def test_a_collection_can_be_reported(self):
        directory, receipt = self.collect()
        self.assertEqual(receipt["response"], {"status": 200, "body_bytes": 4, "body_sha256": hashlib.sha256(b"fast").hexdigest()})
        self.assertEqual(len(self.commands), 4)
        self.assertTrue(all("--I1=32768,8,64" in command for command in self.commands))
        self.assertEqual(report.build(directory)["totals"]["growth"]["Ir"], [6400, 6400])

    def test_wrong_responses_and_failed_servers_are_refused(self):
        cases = {
            "status": {"answer": repr(OK.replace(b"200 OK", b"404 No"))},
            "changing body": {"answer": 'b"HTTP/1.1 200 OK\\r\\nContent-Length: 4\\r\\n\\r\\n%04d" % served'},
            "no length": {"answer": repr(OK.replace(b"Content-Length: 4\r\n", b""))},
            "not HTTP": {"answer": repr(b"hello\r\n\r\n")},
            "exit code": {"code": 3},
            "no readiness": {"server": "raise SystemExit(0)"},
            "no profile": {"write_profile": False},
        }
        for name, options in cases.items():
            with self.subTest(name), self.assertRaises(collector.Refused):
                self.collect(**options)
            for path in (self.root / "out").iterdir():
                path.unlink()
            (self.root / "out").rmdir()

    def test_a_missing_valgrind_leaves_an_unavailable_receipt(self):
        for name in ("server", "loader"):
            (self.root / name).write_bytes(b"x")
        arguments = ["callgrind_collect.py", "--server", str(self.root / "server"), "--loader", str(self.root / "loader"),
                     "--path", "/fast", "--name", "fast", "--output", str(self.root / "out")]
        with patch.object(sys, "argv", arguments), patch.object(collector.subprocess, "run", side_effect=FileNotFoundError), \
                patch("sys.stderr"), self.assertRaises(SystemExit) as stopped:
            collector.main()
        self.assertEqual(stopped.exception.code, 1)
        built = report.build(self.root / "out")
        self.assertEqual((built["status"], built["reason"]), ("unavailable", "valgrind is not installed or does not run"))


if __name__ == "__main__":
    unittest.main()

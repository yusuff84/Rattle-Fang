#!/usr/bin/env python3
"""Controls for the version 2 diagnostic. They need neither Valgrind nor a server."""
import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import diagnostic
import hot_path


def disassembly(*functions):
    """Text in the form of `objdump -d --insn-width=15`. A function is (address, name, [(length, instruction), ...]).

    An instruction of None is a gap that `objdump` does not list, and a negative length leaves out the bytes."""
    lines = []
    for address, name, instructions in functions:
        lines += ["", f"{address:016x} <{name}>:"]
        for length, instruction in instructions:
            listed = f"{'90 ' * length:<45}\t" if length > 0 else ""
            lines.append("\t..." if instruction is None else f"  {address:x}:\t{listed}{instruction}")
            address += abs(length)
    return "\n".join(lines) + "\n"


def profile(requests):
    """`work` calls `leaf` for every request."""
    return f"""positions: instr line
events: Ir
fn=(1) work
0x1000 0 {requests}
cfn=(2) leaf
calls={requests} 0x2000 0
0x1001 0 {requests}
fn=(2)
0x2000 0 {3 * requests}
"""


CODE = {name: {"frame": frame, "size": 1000, "unlisted": 0, "call_sites": 1}
        for name, frame in (("work", 100), ("a", 10), ("b", 20), ("leaf", 40), ("text", 50), ("encode", 60))}
INPUTS = {name: {"sha256": f"{index:064x}", "bytes": 1000 + index} for index, name in enumerate(diagnostic.INPUTS)}


def one(lines=2, growth=4000, frames=("work", "a"), other=0):
    """The details of one repetition: a chain of calls through `frames`. The first function has the lines and growth."""
    functions = {name: {"lines": [], "growth": 0} for name in frames}
    functions[frames[0]] = {"lines": list(range(lines)), "growth": growth}
    return {"functions": functions, "other_growth": other, "calls": list(zip(frames, frames[1:]))}


def record(plaintext=None, encoded=None, **code):
    """A record as it is read from a file."""
    details = {"plaintext": plaintext or [one(frames=("work", "text"))] * 3, "json": encoded or [one(frames=("work", "encode"))] * 3}
    return json.loads(diagnostic.canonical(diagnostic.build(details, {**CODE, **code}, INPUTS)))


class Code(unittest.TestCase):
    def test_the_size_includes_the_last_instruction_and_not_a_gap(self):
        code = diagnostic.parse_code(disassembly(
            (0x1000, "one", [(1, "ret")]),
            (0x1010, "jump", [(1, "push   %rbp"), (7, "sub    $0x7f8,%rsp"), (5, "call   1000 <one>"), (5, "jmp    1000 <one>")]),
            (0x1100, "padded", [(1, "ret"), (15, "data16 cs nopw 0x0(%rax,%rax,1)")])))
        self.assertEqual({function: found["size"] for function, found in code.items()}, {"one": 1, "jump": 18, "padded": 16})
        self.assertEqual(code["jump"], {"frame": 8 + 8 + 0x7f8, "size": 18, "unlisted": 0, "call_sites": 0})
        self.assertEqual(code["one"]["call_sites"], 1)

    def test_a_disassembly_without_instruction_bytes_is_refused(self):
        for text in ("", "0000000000001000 <work>:\n    1000:\tpush   %rbp\n"):
            with self.assertRaises(ValueError):
                diagnostic.parse_code(text)

    def test_unlisted_gaps_are_not_padding(self):
        code = diagnostic.parse_code(disassembly(
            (0x1000, "inside", [(1, "push   %rbp"), (30, None), (1, "ret")]), (0x1100, "after", [(1, "ret"), (30, None)]),
            (0x1200, "no bytes", [(-3, "nop"), (1, "ret")])))
        self.assertEqual({function: (found["size"], found["unlisted"]) for function, found in code.items()},
                         {"inside": (32, 30), "after": (1, 0), "no bytes": (4, 3)})

    def test_missing_evidence_is_not_zero(self):
        code = diagnostic.parse_code(disassembly(
            (0x1000, "leaf", [(1, "ret")]), (0x1100, "last", [(1, "push   %rbp"), (-1, "ret")]), (0x1200, "empty", [])))
        self.assertEqual(code["leaf"], {"frame": 8, "size": 1, "unlisted": 0, "call_sites": 0})
        self.assertEqual(code["last"], {"frame": 16, "size": None, "unlisted": None, "call_sites": 0})
        self.assertEqual(code["empty"], {"frame": None, "size": None, "unlisted": None, "call_sites": 0})
        found = diagnostic.build({"json": [one(frames=("work", "unknown"))] * 3}, CODE, INPUTS)
        self.assertEqual(found["functions"]["unknown"], dict.fromkeys(("frame", "size", "unlisted", "call_sites")))

    def frame(self, *instructions):
        return diagnostic.parse_code(disassembly((0x1000, "f", [(4, one) for one in instructions])))["f"]["frame"]

    def test_a_reservation_that_the_parser_cannot_count_has_no_frame(self):
        for instruction in ("sub    %rax,%rsp", "subq   %rax,%rsp", "add    $0xffffffffffffff80,%rsp", "sub    $0xffffffffffffff80,%rsp"):
            for before in ([], ["push   %rbp", "call   1000 <f>"]):
                self.assertIsNone(self.frame(*before, instruction))
        # The check of the stack limit, the release of a frame and an alignment do not reserve a countable size.
        for instruction in ("cmp    %r15,%rsp", "add    $0x80,%rsp", "mov    %rsp,%rbp", "sub    %rax,%rcx",
                            "and    $0xffffffffffffffc0,%rsp"):
            self.assertEqual(self.frame(instruction), 8)

    def test_a_reservation_only_after_the_prologue_has_no_frame(self):
        for instruction in ("lea    -0x58(%rsp),%rsp", "sub    $0x58,%rsp"):
            self.assertEqual(self.frame(*["nop"] * 39, instruction), 96)
            self.assertIsNone(self.frame(*["nop"] * 40, instruction))
            self.assertIsNone(self.frame("call   1000 <f>", instruction))
            # A branch that reserves again does not hide the frame of the prologue.
            self.assertEqual(self.frame(instruction, "call   1000 <f>", instruction), 96)
        self.assertEqual(self.frame("ret", *["nop"] * 40, "push   $0x76fffff8"), 8)


class Selection(unittest.TestCase):
    """Growth for 2,000 additional requests, so 1,000 is the limit."""

    def select(self, calls):
        found = diagnostic.select(calls)
        self.assertEqual(diagnostic.select(dict(reversed(calls.items()))), found)
        return found

    def test_the_limit_applies_to_one_caller_and_to_the_sum(self):
        for count, ordinary in ((999, False), (1000, True), (1200, True)):
            expected = ({"work", "leaf"}, {("work", "leaf")}) if ordinary else (set(), set())
            self.assertEqual(self.select({("work", "leaf"): count}), expected)
        base = {("work", "a"): 2000, ("work", "b"): 2000}
        for counts, ordinary in (((600, 600), True), ((500, 500), True), ((500, 499), False)):
            shared = {("a", "leaf"): counts[0], ("b", "leaf"): counts[1]}
            functions, calls = self.select({**base, **shared})
            self.assertEqual(functions, {"work", "a", "b"} | ({"leaf"} if ordinary else set()))
            self.assertEqual(calls, set(base) | (set(shared) if ordinary else set()))

    def test_a_negative_growth_counts_in_the_sum_but_supports_nothing(self):
        base = {("work", "a"): 2000, ("work", "b"): 2000, ("a", "leaf"): 700, ("b", "leaf"): 600}
        self.assertNotIn("leaf", self.select({**base, ("sweep", "leaf"): -301})[0])
        functions, calls = self.select({**base, ("work", "leaf"): -300})
        self.assertIn("leaf", functions)
        self.assertEqual(calls, set(base))

    def test_a_rare_caller_or_call_supports_nothing(self):
        calls = {("work", "a"): 2000, ("a", "leaf"): 600, ("sweep", "leaf"): 600}
        self.assertEqual(self.select(calls), ({"work", "a", "leaf"}, {("work", "a"), ("a", "leaf")}))
        calls = {("work", "a"): 2000, ("work", "b"): 2000, ("a", "leaf"): 1200, ("b", "leaf"): 600}
        self.assertEqual(self.select(calls)[1], {("work", "a"), ("work", "b"), ("a", "leaf")})

    def test_a_recursive_call_is_not_another_caller(self):
        calls = {("work", "a"): 2000, ("work", "b"): 2000, ("a", "leaf"): 600, ("b", "leaf"): 600, ("leaf", "leaf"): 1200}
        self.assertEqual(self.select(calls), ({"work", "a", "b", "leaf"}, set(calls)))


class Details(unittest.TestCase):
    def test_every_observed_instruction_counts_with_its_sign(self):
        # `start` runs only in the low profile, and one address of `work` runs less often in the high one.
        low = {("work", 0x1000): 500, ("work", 0x1040): 90, ("start", 0x5000): 3000}, {("work", "leaf"): 500}
        high = ({("work", 0x1000): 2500, ("work", 0x1040): 50, ("leaf", 0x2000): 2000, ("sweep", 0x3000): 1000},
                {("work", "leaf"): 2500})
        found = diagnostic.detail(low, high)
        self.assertEqual(found["functions"], {"work": {"lines": {0x40}, "growth": 1960}, "leaf": {"lines": {0x80}, "growth": 2000}})
        self.assertEqual(found["other_growth"], -2000)
        total = sum(kept["growth"] for kept in found["functions"].values()) + found["other_growth"]
        self.assertEqual(total, sum(high[0].values()) - sum(low[0].values()))
        metrics = diagnostic.summarize(found, CODE)
        self.assertEqual([metrics[metric] for metric in diagnostic.METRICS], [2, 3960, -2000, 140])

    def test_profiles_without_an_ordinary_function_are_refused(self):
        same = {("work", 0x1000): 500}, {("work", "leaf"): 500}
        with self.assertRaises(ValueError):
            diagnostic.detail(same, same)


class Stack(unittest.TestCase):
    def deepest(self, calls, frames):
        found = diagnostic.deepest(set(frames), calls, frames)
        self.assertEqual(diagnostic.deepest(set(frames), calls[::-1], frames), found)
        return found

    def test_mutual_recursion_counts_each_function_once_in_any_order(self):
        # Version 1 gives 110 or 130, depending on the order.
        self.assertEqual(self.deepest([("a", "b"), ("b", "a"), ("x", "b")], {"a": 20, "b": 10, "x": 100}),
                         (130, [["x"], ["a", "b"]]))

    def test_a_group_is_a_conservative_estimate(self):
        # Only `a` connects `b`, `c` and `d`, so the deepest simple path is b, a, c, leaf with 111.
        calls = [("a", "b"), ("b", "a"), ("a", "c"), ("c", "a"), ("a", "d"), ("d", "a"), ("c", "leaf")]
        self.assertEqual(self.deepest(calls, {"a": 1, "b": 10, "c": 95, "d": 3, "leaf": 5}), (114, [["a", "b", "c", "d"], ["leaf"]]))

    def test_without_mutual_recursion_the_path_is_simple(self):
        calls = [("x", "a"), ("x", "b"), ("a", "leaf"), ("b", "leaf"), ("a", "a")]
        self.assertEqual(self.deepest(calls, {"x": 100, "a": 20, "b": 10, "leaf": 5}), (125, [["x"], ["a"], ["leaf"]]))

    def test_the_graph_has_limits(self):
        # 2 ** 200 paths, and more levels than Python allows for recursion.
        ladder = [(f"{side}{level}", f"{other}{level + 1}") for level in range(200) for side in "ab" for other in "ab"]
        self.assertEqual(self.deepest(ladder, {f"{side}{level}": 1 for level in range(201) for side in "ab"})[0], 201)
        chain = [(f"{level}", f"{level + 1}") for level in range(1500)]
        self.assertEqual(self.deepest(chain, {f"{level}": 1 for level in range(1501)})[0], 1501)
        frames, calls = {"a": 1, "b": 2, "c": 3}, [("a", "b"), ("b", "c")]
        for functions, edges, refused in ((3, 2, False), (2, 2, True), (3, 1, True)):
            with mock.patch.multiple(diagnostic, MAX_FUNCTIONS=functions, MAX_CALLS=edges):
                with self.assertRaises(ValueError) if refused else contextlib.nullcontext():
                    self.assertEqual(self.deepest(calls, frames)[0], 6)


class Record(unittest.TestCase):
    def test_each_metric_has_the_details_of_its_own_repetition(self):
        found = record([one(5, 10000, ("work", "a"), 4000), one(7, 6000, ("work", "text"), 6000),
                        one(9, 8000, ("work", "leaf"), 2000)])
        workload = found["workloads"]["plaintext"]
        self.assertEqual(workload["chosen"], {"code_lines": 1, "growth": 2, "other_growth": 0, "stack_bytes": 2})
        self.assertEqual([one["stack_bytes"] for one in workload["repetitions"]], [110, 150, 140])
        self.assertEqual(diagnostic.chosen(found, "plaintext", "stack_bytes")["path"], [["work"], ["leaf"]])
        self.assertEqual(set(diagnostic.by_name(found, "plaintext")), {"work", "text"})

    def test_the_first_repetition_wins_a_tie(self):
        found = record([one(9, 8000), one(7, 8000), one(7, 6000)])
        self.assertEqual(found["workloads"]["plaintext"]["chosen"],
                         {"code_lines": 1, "growth": 0, "other_growth": 0, "stack_bytes": 0})

    def test_the_median_is_selected_before_rounding(self):
        # Every value rounds to 4 or 0 instructions per request, so rounded values would tie.
        found = record([one(growth=8400, other=-900), one(growth=8001, other=-1), one(growth=8000, other=-600)])
        workload = found["workloads"]["plaintext"]
        self.assertEqual([one["growth"] for one in workload["repetitions"]], [8400, 8001, 8000])
        self.assertEqual((workload["chosen"]["growth"], workload["chosen"]["other_growth"]), (1, 2))
        text = diagnostic.report(found)
        self.assertIn("| plaintext | Instructions, ordinary functions | 4 |", text)
        self.assertIn("| plaintext | Instructions, all other functions | 0 |", text)

    def test_the_medians_of_subsets_need_not_add_up(self):
        found = record([one(growth=2000, other=6000), one(growth=4000, other=2000), one(growth=6000, other=8000)])
        selected = [diagnostic.chosen(found, "plaintext", metric)[metric] for metric in diagnostic.GROWTH]
        self.assertEqual(selected, [4000, 6000])
        totals = [one["growth"] + one["other_growth"] for one in found["workloads"]["plaintext"]["repetitions"]]
        self.assertEqual(totals, [8000, 6000, 14000])


class Measuring(unittest.TestCase):
    def measure(self, change=None):
        """The record and the expected inputs of a run, after `change` removes or extends one file."""
        listing = disassembly((0x1000, "work", [(1, "push   %rbp"), (5, "call   2000 <leaf>")]), (0x2000, "leaf", [(1, "ret")]))
        with tempfile.TemporaryDirectory() as directory:
            files = {"server": b"\x7fELF"}
            for name in diagnostic.PROFILES:
                files[name] = f"# {name}\n{profile(int(name.split('-')[1]))}".encode()
            for name, data in files.items():
                Path(directory, name).write_bytes(data)
            if change:
                change(Path(directory))
            with mock.patch.object(diagnostic.subprocess, "check_output", return_value=listing.encode()):
                found = diagnostic.measure(Path(directory, "server"), Path(directory))
        files["disassembly"] = listing.encode()
        return found, {name: {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)} for name, data in files.items()}

    def test_a_record_names_the_exact_inputs(self):
        found, expected = self.measure()
        self.assertEqual(found["inputs"], expected)
        self.assertEqual(len(expected), 14)
        self.assertTrue(diagnostic.consistent(json.loads(diagnostic.canonical(found))))
        repetition = found["workloads"]["json"]["repetitions"][0]
        self.assertEqual([repetition[metric] for metric in diagnostic.METRICS], [2, 8000, 0, 24])

    def test_another_input_has_another_identity(self):
        for name in ("server", diagnostic.PROFILES[-1]):
            found, expected = self.measure(lambda directory: (directory / name).write_bytes((directory / name).read_bytes() + b"\n"))
            self.assertEqual([one for one in expected if found["inputs"][one] != expected[one]], [name])

    def test_a_missing_input_is_refused(self):
        for name in ("server", diagnostic.PROFILES[-1]):
            with self.assertRaises(FileNotFoundError):
                self.measure(lambda directory: (directory / name).unlink())


class Loading(unittest.TestCase):
    def run_report(self, current, previous=None):
        """The output of `report`. A record is a value to store, or None for no file."""
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory, name) for name in ("diagnostic.json", "previous.json")]
            for path, value in zip(paths, (current, previous)):
                if value is not None:
                    path.write_text(value if isinstance(value, str) else json.dumps(value))
            command = ["diagnostic.py", "report", str(paths[0]), "--previous", str(paths[1]), "--revision", "abc"]
            output = io.StringIO()
            with mock.patch.object(sys, "argv", command), contextlib.redirect_stdout(output):
                diagnostic.main()
            return output.getvalue()

    def refused(self):
        """(What is wrong, a record that must be refused)."""
        yield from (("empty", ""), ("a list", "[]"), ("no version", {}))
        for version in (None, 1, 3, "2", 2.0):
            yield f"version {version!r}", {**record(), "version": version}
        for form in (None, 1, 3, "2", 2.0):
            yield f"format {form!r}", {**record(), "format": form}
        yield "an earlier record without a format", {name: value for name, value in record().items() if name != "format"}

        def changed(name, change):
            found = record([one(5, 10000), one(7, 6000, ("work", "text")), one(9, 8000, ("work", "leaf"))])
            change(found, found["workloads"]["plaintext"], found["workloads"]["plaintext"]["repetitions"][1])
            return name, found

        for part in ("requests", "inputs", "workloads", "functions"):
            yield changed(f"no {part}", lambda found, workload, middle: found.pop(part))
        for part in ("chosen", "repetitions"):
            yield changed(f"no {part}", lambda found, workload, middle: workload.pop(part))
        for part in record()["workloads"]["json"]["repetitions"][0]:
            yield changed(f"no {part} in a repetition", lambda found, workload, middle: middle.pop(part))
        for metric in diagnostic.METRICS:
            yield changed(f"no chosen {metric}", lambda found, workload, middle: workload["chosen"].pop(metric))
            for wrong in (0, 1, 2, 3, None):
                name, found = changed(f"{metric} from repetition {wrong}", lambda *_: None)
                chosen = found["workloads"]["plaintext"]["chosen"]
                if chosen[metric] != wrong:
                    chosen[metric] = wrong
                    yield name, found
            # Nothing else in the record depends on `other_growth`, so another valid integer cannot be found.
            if metric != "other_growth":
                yield changed(f"another {metric}", lambda found, workload, middle: middle.update({metric: middle[metric] + 1}))
            yield changed(f"{metric} is not an integer",
                          lambda found, workload, middle: middle.update({metric: float(middle[metric])}))
        yield changed("other requests", lambda found, workload, middle: found.update(requests=1000))
        yield changed("no json", lambda found, workload, middle: found["workloads"].pop("json"))
        yield changed("another workload", lambda found, workload, middle: found["workloads"].update(other=workload))
        yield changed("two repetitions", lambda found, workload, middle: workload["repetitions"].pop())
        yield changed("repetitions in another order", lambda found, workload, middle: workload["repetitions"].reverse())
        yield changed("the path of another repetition",
                      lambda found, workload, middle: middle.update(path=workload["repetitions"][0]["path"]))
        yield changed("the functions of another repetition",
                      lambda found, workload, middle: middle.update(functions=workload["repetitions"][0]["functions"]))
        yield changed("no functions", lambda found, workload, middle: middle.update(functions={}, calls=[]))
        yield changed("one more line", lambda found, workload, middle: middle["functions"]["work"]["lines"].append(99))
        yield changed("a line twice", lambda found, workload, middle: middle["functions"]["work"]["lines"].append(6))
        yield changed("a negative line", lambda found, workload, middle: middle["functions"]["work"]["lines"].insert(0, -1))
        yield changed("a fractional growth", lambda found, workload, middle: middle["functions"]["work"].update(growth=6000.0))
        yield changed("another growth", lambda found, workload, middle: middle["functions"]["work"].update(growth=1))
        yield changed("a fractional other growth", lambda found, workload, middle: middle.update(other_growth=0.0))
        yield changed("no call", lambda found, workload, middle: middle["calls"].clear())
        yield changed("a call twice", lambda found, workload, middle: middle["calls"].append(["work", "text"]))
        yield changed("a call of an unknown function", lambda found, workload, middle: middle["calls"].append(["work", "x"]))
        yield changed("an unknown field", lambda found, workload, middle: middle.update(note=1))
        yield changed("no code of a function", lambda found, workload, middle: found["functions"].pop("text"))
        yield changed("code of an unused function", lambda found, workload, middle: found["functions"].update(x=CODE["a"]))
        yield changed("another frame", lambda found, workload, middle: found["functions"]["text"].update(frame=58))
        yield changed("a frame below the return address", lambda found, workload, middle: found["functions"]["a"].update(frame=0))
        yield changed("a negative size", lambda found, workload, middle: found["functions"]["text"].update(size=-1))
        for part in CODE["a"]:
            yield changed(f"no {part}", lambda found, workload, middle: found["functions"]["text"].pop(part))
        for name, wrong in (("a size of zero", {"size": 0}), ("a size without its unlisted bytes", {"unlisted": None}),
                            ("unlisted bytes without a size", {"size": None}), ("only unlisted bytes", {"unlisted": 1000}),
                            ("negative unlisted bytes", {"unlisted": -1}), ("a fractional size", {"size": 1000.0}),
                            ("only the call sites unavailable", {"call_sites": None}), ("negative call sites", {"call_sites": -1}),
                            ("an unavailable frame that was counted", {"frame": None}), ("an unknown field", {"note": 1})):
            yield changed(name, lambda found, workload, middle: found["functions"]["text"].update(wrong))
        for name in ("server", "disassembly", diagnostic.PROFILES[0]):
            yield changed(f"no input {name}", lambda found, workload, middle: found["inputs"].pop(name))
            for wrong in ({}, {"bytes": 1}, {"sha256": "0" * 64}, {"sha256": "0" * 63, "bytes": 1}, {"sha256": "A" * 64, "bytes": 1},
                          {"sha256": "0" * 64 + "\n", "bytes": 1}, {"sha256": None, "bytes": 1}, {"sha256": "0" * 64, "bytes": 0},
                          {"sha256": "0" * 64, "bytes": 1.0}, {"sha256": "0" * 64, "bytes": 1, "path": "x"}):
                yield changed(f"input {name} is {wrong}", lambda found, workload, middle: found["inputs"].update({name: wrong}))
        yield changed("another input", lambda found, workload, middle: found["inputs"].update(other=INPUTS["server"]))

    def test_a_consistent_record_is_accepted(self):
        text = self.run_report(record(), record())
        self.assertIn("What changed since `abc`", text)
        self.assertNotIn("not comparable", text)

    def test_unavailable_values_are_accepted(self):
        for code in (dict.fromkeys(CODE["text"]), {**CODE["text"], "size": None, "unlisted": None}, {**CODE["text"], "frame": None}):
            self.assertNotIn("not comparable", self.run_report(record(text=code), record(text=code)))

    def test_a_record_that_does_not_follow_from_its_details_is_refused(self):
        for name, current in self.refused():
            with self.subTest(name), self.assertRaises(ValueError):
                self.run_report(current, record())
        with self.assertRaises(FileNotFoundError):
            self.run_report(None, record())

    def test_such_an_earlier_record_is_not_compared(self):
        for name, previous in (("no file", None), *self.refused()):
            with self.subTest(name):
                text = self.run_report(record(), previous)
                self.assertIn("The earlier record is not comparable: ", text)
                self.assertIn("No comparison with an earlier version 2 record is available.", text)
                self.assertNotIn("What changed since", text)

    def test_a_record_too_large_for_the_estimate_is_refused(self):
        current = record()
        with mock.patch.object(diagnostic, "MAX_FUNCTIONS", 1), self.assertRaises(ValueError):
            self.run_report(current)


class Report(unittest.TestCase):
    def test_both_workloads_show_their_own_functions_and_stack(self):
        after = record(encoded=[one(5, frames=("work", "encode"))] * 3)
        text = diagnostic.report(after)
        for name, function, total in (("plaintext", "text", 150), ("json", "encode", 160)):
            section = text.split(f"### Largest functions, {name}\n")[1].split("###")[0]
            self.assertIn(f"Stack estimate, {name}: `work` 100 → `{function}` {total - 100}\n", section)
            self.assertIn(f"| `{function}` | 0 | 1,000 | {total - 100} | 1 |", section)
            self.assertIn(f"| {name} | Stack estimate, bytes | {total} |", text)
        text = diagnostic.report(after, record(), "abc")
        self.assertIn("| None |", text.split("on `master`, plaintext\n")[1].split("###")[0])
        self.assertIn("| `work` | 2 → 5 | 1,000 | 100 | 1 |", text.split("on `master`, json\n")[1])
        self.assertIn("| json | 64-byte code lines | 2 | 5 |", text)

    def test_a_missing_name_is_not_reported_as_inlined(self):
        text = diagnostic.report(record([one(frames=("work", "leaf"))] * 3), record(), "abc")
        self.assertIn("| `leaf` (new on this path) | 0 | – → 1,000 | – → 40 | – → 1 |", text)
        self.assertIn("| `text` (gone from this path) | 0 | 1,000 → – | 50 → – | 1 → – |", text)
        self.assertIn("can be inlined, renamed or no longer called", text)

    def test_unavailable_is_shown_and_differs_from_zero(self):
        text = diagnostic.report(record(), record(), "abc")
        self.assertIn("- Code bytes unavailable: 0 of 2 functions\n- Frame unavailable: 0 of 2 functions\n"
                      "- Code with unlisted bytes: 0 of 2 functions\n", text)
        self.assertNotIn("(incomplete)", text)
        text = diagnostic.report(record(text=dict.fromkeys(CODE["text"])), record(text={**CODE["text"], "call_sites": 0}), "abc")
        self.assertIn("| `text` | 0 | 1,000 → unavailable | 50 → unavailable | 0 → unavailable |", text)
        self.assertIn("| plaintext | Stack estimate, bytes | 150 | 108 (incomplete) |", text)
        self.assertIn("`work` 100 → `text` unavailable\n", text)
        self.assertIn("- Code bytes unavailable: 1 of 2 functions: `text`\n"
                      "- Frame unavailable: 1 of 2 functions: `text`\n", text)
        text = diagnostic.report(record(text={**CODE["text"], "unlisted": 16}))
        self.assertIn("- Code with unlisted bytes: 1 of 2 functions: `text`\n", text)

    def test_a_sum_of_instances_with_an_unavailable_part_is_unavailable(self):
        instances = {"f#aa": CODE["a"], "f#bb": {**CODE["b"], "size": None, "unlisted": None}}
        found = record([one(frames=("work", *instances))] * 3, **instances)
        self.assertEqual(diagnostic.by_name(found, "plaintext")["f"], [0, None, 20, 2])

    def test_the_report_names_its_inputs_and_proxies(self):
        text = diagnostic.report(record())
        for name, value in INPUTS.items():
            self.assertIn(f"| {name} | {value['bytes']:,} | `{value['sha256']}` |\n", text)
        self.assertIn("diagnostic proxies", text)
        self.assertIn("not physical measurements of cache misses or resident memory", text)

    def test_a_group_is_labelled_as_an_estimate(self):
        looped = one(frames=("work", "a", "b"))
        looped["calls"].append(("b", "a"))
        text = diagnostic.report(record([looped] * 3))
        self.assertIn("`work` 100 → (`a` 10 + `b` 20: conservative estimate, not a simple path)\n", text)
        self.assertEqual(text.count("not a simple path"), 1)

    def test_the_report_and_the_gate_stay_separate(self):
        self.assertIn("has no budget and does not decide the check", diagnostic.report(record()))
        # The gate cannot read a version 2 record as its own result.
        budget = json.loads((HERE / "budget.json").read_text())
        with self.assertRaises(KeyError):
            hot_path.exceeded(record(), budget)


if __name__ == "__main__":
    unittest.main()

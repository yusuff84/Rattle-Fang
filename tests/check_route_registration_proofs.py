"""Prove that the route registration contracts reject wrong decisions.

Hosted CI only. Each planted mistake goes into a copy of the committed code
and through the proof-enabled build, where the theorem of the library and the
theorem of the library with its tests must both refuse the changed function.
Equivalent code and the unchanged one must prove.
"""
import importlib.util
import io
from pathlib import Path
import subprocess
import tarfile
import tempfile


ROOT = Path(__file__).resolve().parents[1]
PATTERN = "src/routing/pattern.rt"
TABLE = "src/routing/table.rt"
ROUTING = "src/routing.rt"
ANSWERS = "proofs/Lib.antt"

# `python3 -I` leaves this directory out of the path, so load the shared build helpers by file.
_spec = importlib.util.spec_from_file_location("head_lines_proofs", ROOT / "tests/check_head_lines_proofs.py")
shared = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shared)

DEFECTS = (
    (PATTERN, "part_length", "if byte == b'/' {", "if byte == b':' {", "parts split at another byte"),
    (PATTERN, "is_name", "name[0].is_ascii_digit()", "false", "name starts with a digit"),
    (PATTERN, "compile", "offset < literal", "offset <= literal", "first part of the pattern taken as literal"),
    (PATTERN, "compile", " || is_plain(part)", "", "plain part refused"),
    (PATTERN, "compile", " || has(&names, name)", "", "repeated capture name"),
    (PATTERN, "compile", "names.len() >= CAPTURE_LIMIT", "names.len() > CAPTURE_LIMIT", "17 captures"),
    (PATTERN, "compile", "marker == b'*' && !tail.is_empty()", "false", "wildcard before the end"),
    (PATTERN, "is_alike", "(Segment::Param(_), Segment::Param(_)) => true", "(Segment::Param(_), Segment::Wild(_)) => true",
     "capture and wildcard confused"),
    (PATTERN, "same_shape", "return other.is_empty();", "return true;", "longer pattern has the same shape"),
    (TABLE, "impl-Table-conflicts", "route.0.method.as_slice() == entry.method.as_slice() && ", "",
     "methods not compared"),
    (TABLE, "impl-Table-insert", "if self.conflicts(&route.0) { return false; }", "", "duplicate route added"),
    (TABLE, "impl-Table-truncate", "self.routes.truncate(count);", "let _ = count;", "routes not removed"),
    (TABLE, "impl-Table-into_sorted", "one.0.method.as_slice().cmp(other.0.method.as_slice())",
     "other.0.method.as_slice().cmp(one.0.method.as_slice())", "methods in descending order"),
    (TABLE, "allowed_methods", "last != entry.method.as_slice() && ", "", "method listed twice"),
    (TABLE, "allowed_methods", 'value.extend_from_bytes(b", ");', 'value.extend_from_bytes(b",");', "another separator"),
    (ROUTING, "compose_path", "    path.extend_from_slice(local);\n", "", "pattern left out of the path"),
    (ROUTING, "compile_entry", "compile(&path, literal)?", "compile(&path, 0)?", "prefix read as a pattern"),
    (ROUTING, "compile_entry", "method.len() > key_limit() - path.len()", "method.len() > key_limit()", "key too long"),
    (ROUTING, "impl-RouterBuilder-add", "compile_entry(method, path, prefix.len(), ", "compile_entry(method, path, 0, ",
     "markers of a group read as captures"),
    (ROUTING, "impl-RouterBuilder-mount", "        if mounted.is_err() { self.table.truncate(before); }\n", "",
     "part of a refused module stays"),
    (ROUTING, "impl-RouterBuilder-add_below", "prefix.len() + literal", "prefix.len()", "prefix of a module route read as a pattern"),
)

EQUIVALENT = (
    (PATTERN, "if byte == b':' || byte == b'*' { return false; }", "if byte == b'*' || byte == b':' { return false; }"),
    (TABLE, "        if self.conflicts(&route.0) { return false; }\n        self.routes.push(route);\n        true\n",
     "        let fits = !self.conflicts(&route.0);\n        if fits { self.routes.push(route); }\n        fits\n"),
)


def contract_of(source, function, answers):
    """The contract of the function rejects, or a step of the answer written for that contract."""
    module = "routing" if source == ROUTING else "routing-" + Path(source).stem
    name = f"{module}-{function}"
    message = f"`{name}` has goals that its tactic doesn't prove"

    def accepted(found, path, line):
        if path == ANSWERS:
            return (shared.enclosing(answers, line) or "").startswith(name + "-")
        return found == message and path == source
    return accepted


def main():
    snapshot = subprocess.check_output(
        ["git", "archive", "HEAD", "--", *shared.INPUTS], cwd=ROOT, timeout=60,
    )
    with tempfile.TemporaryDirectory(prefix="fang-route-registration-proof-") as directory:
        work = Path(directory)
        with tarfile.open(fileobj=io.BytesIO(snapshot), mode="r:") as archive:
            archive.extractall(work, filter="data")
        originals = {source: (work / source).read_bytes().decode("utf-8") for source in (PATTERN, TABLE, ROUTING)}
        answers = (work / ANSWERS).read_bytes().decode("utf-8")

        def plant(source, old, new):
            changed = shared.replace_one(originals[source], old, new, source)
            (work / source).write_bytes(changed.encode("utf-8"))

        def restore():
            for source, original in originals.items():
                (work / source).write_bytes(original.encode("utf-8"))

        try:
            for change in EQUIVALENT:
                plant(*change)
            if shared.build(work).returncode != 0:
                raise AssertionError("equivalent code did not prove")
            print("equivalent code accepted", flush=True)

            for source, function, old, new, description in DEFECTS:
                restore()
                plant(source, old, new)
                print(f"{function} ({description}): {old!r} -> {new!r}", flush=True)
                shared.require_rejection(shared.build(work, negative=True), function, contract_of(source, function, answers))
                print(f"both production and test theorem reject {function}: {description}", flush=True)

            restore()
            if shared.build(work).returncode != 0:
                raise AssertionError("restored original code did not prove")
            print(f"restored original code accepted; rejected {len(DEFECTS)} defects", flush=True)
        finally:
            subprocess.run(["bazel", "shutdown"], cwd=work, check=False, timeout=60)


if __name__ == "__main__":
    main()

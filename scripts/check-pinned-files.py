"""Compare the file identities and file lists that the checks pin with the Git index.

Report every difference in one run:

    stale    the content or the mode of a pinned file differs from its pin
    missing  the tree has a file that the pinned list omits
    extra    the pin names a file that the tree does not have or the list must not name
    no pins  a covered file cannot be read or holds no pins where this script expects them

The script reads the pins and the selection rules from the checks that own them
and never changes a file. A changed pin remains a reviewed edit. Pins of the
Rattle toolchain and of other external inputs are outside its scope.
"""

import ast
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

PACKAGES = PurePosixPath("packages")
ROSTERS = {
    f"packages/{name}/ci/dependency-roster.json"
    for name in ("fang-session-store", "fang-session-store-postgres", "fang-session-store-postgres-ops")
}
LOG_HELPERS = {
    "packages/fang-session-store-postgres/ci/check_hosted.py",
    "packages/fang-session-store-postgres-ops/ci/check_hosted.py",
}
HELPERS = LOG_HELPERS | {
    "packages/fang-session-store/ci/check_graph.py",
    "packages/fang-session-store/ci/check_hosted.py",
    "packages/fang-session-store/ci/materialize.py",
    "packages/fang-session-store-postgres/ci/check_authority_graph.py",
    "packages/fang-session-store-postgres-ops/ci/check_authority_graph.py",
}
REGULAR_MODES = ("100644", "100755")
IDENTITY = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


class NoPins(Exception):
    """A covered file does not hold its pins in the expected form."""


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def assignments(tree, name):
    """Return the values assigned to a name, at any depth."""
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)
    ]


def assigned(tree, name):
    """Return the value of the only assignment to a name."""
    values = assignments(tree, name)
    if len(values) != 1:
        raise NoPins(f"expected one assignment to {name}, found {len(values)}")
    return values[0]


def calls(tree, name):
    """Return the calls of a function, by its plain name or as an attribute."""
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (getattr(node.func, "id", None) == name or getattr(node.func, "attr", None) == name)
    ]


def resolve(node, names):
    """Evaluate the path expressions that the package checks use."""
    match node:
        case ast.Constant(value=str(text)):
            return PurePosixPath(text)
        case ast.Name(id=name) if name in names:
            return names[name]
        case ast.Attribute(value=value, attr="parent"):
            return resolve(value, names).parent
        case ast.Attribute(attr=name) if name in names:
            return names[name]
        case ast.BinOp(left=left, op=ast.Div(), right=right):
            return resolve(left, names) / resolve(right, names)
        case ast.Call(func=ast.Name(id="Path"), args=[value]):
            return resolve(value, names)
        case ast.Call(func=ast.Attribute(value=value, attr="resolve")):
            return resolve(value, names)
    raise NoPins(f"cannot resolve the path {ast.unparse(node)}")


class Check:
    def __init__(self, root):
        self.root = root
        self.findings = []
        self.pins = 0
        self.entries = {}
        self.contents = {}
        for record in self.git("ls-files", "--stage", "-z").split(b"\0")[:-1]:
            identity, path = record.decode().split("\t", 1)
            mode, blob, stage = identity.split(" ")
            if stage != "0":
                sys.exit(f"Resolve the merge conflict in {path} first")
            self.entries[path] = (mode, blob)

    def git(self, *arguments):
        return subprocess.check_output(["git", "--no-replace-objects", *arguments], cwd=self.root)

    def read(self, path):
        if self.entries.get(path, ("", ""))[0] not in REGULAR_MODES:
            raise NoPins("the file does not exist")
        if path not in self.contents:
            self.contents[path] = self.git("cat-file", "blob", self.entries[path][1])
        return self.contents[path]

    def parse(self, path):
        return ast.parse(self.read(path), path)

    def load(self, path):
        """Run the top level of a check for the constants and rules it defines."""
        namespace = {"__name__": "pinned_files", "__file__": str(self.root / path)}
        exec(compile(self.read(path), path, "exec"), namespace)
        return namespace

    def report(self, source, kind, path, detail=""):
        self.findings.append(f"{source}: {kind}: {path}" + (f" ({detail})" if detail else ""))

    def identity(self, source, path, pinned, actual):
        """Compare one pinned identity. `actual` computes the current one."""
        if not IDENTITY.fullmatch(pinned):
            raise NoPins(f"the pin of {path} is not a full identity")
        self.pins += 1
        if self.entries.get(path, ("", ""))[0] not in REGULAR_MODES:
            self.report(source, "extra", path, "no such regular file")
        elif (current := actual()) != pinned:
            self.report(source, "stale", path, f"pinned {pinned}, current {current}")

    def blob(self, source, path, pinned):
        self.identity(source, path, pinned, lambda: self.entries[path][1])

    def digest(self, source, path, pinned):
        self.identity(source, path, pinned, lambda: sha256(self.read(path)))

    def identities(self, source, pinned, actual):
        """Compare a complete map from paths to modes and blobs."""
        self.pins += len(pinned)
        for path in sorted(pinned.keys() | actual.keys()):
            if path not in actual:
                reason = "not selected by the check" if path in self.entries else "no such file"
                self.report(source, "extra", path, reason)
            elif path not in pinned:
                self.report(source, "missing", path)
            elif pinned[path] != actual[path]:
                old, new = (" ".join(identity) for identity in (pinned[path], actual[path]))
                self.report(source, "stale", path, f"pinned {old}, current {new}")

    def names(self, source, label, pinned, prefixes, suffix, complete=True):
        """Compare a pinned list of names with the files below some directories."""
        if not pinned:
            raise NoPins(f"{label} is empty")
        self.pins += len(pinned)
        actual = {path for path in self.entries if path.startswith(prefixes) and path.endswith(suffix)}
        for path in sorted(set(pinned) - actual):
            self.report(source, "extra", path, f"{label}: no such file")
        for path in sorted({path for path in pinned if pinned.count(path) > 1}):
            self.report(source, "extra", path, f"{label}: listed more than once")
        if complete:
            for path in sorted(actual - set(pinned)):
                self.report(source, "missing", path, label)

    def roster(self, source):
        """Compare a dependency roster, selected by the rule of the check beside it."""
        rows = json.loads(self.read(source))["rows"]
        pinned = {row["path"]: (row["mode"], row["sha"]) for row in rows}
        if len(pinned) != len(rows):
            raise NoPins("the roster lists a path more than once")
        package = source.split("/")[1]
        checker = str(PurePosixPath(source).with_name("check_hosted.py"))
        rules = self.load(checker)
        selected = set(rules["PKGS"] if "PKGS" in rules else rules["PACKAGES"]) - {package}
        actual = {
            path: identity
            for path, identity in self.entries.items()
            if path.startswith("packages/")
            and path.split("/")[1] in selected
            and rules["selected_pin"](path)
        }
        self.identities(source, pinned, actual)
        # One checker also pins the length, which goes stale when a refreshed roster grows.
        for length in re.findall(rb'len\(manifest\["rows"\]\)\s*==\s*(\d+)', self.read(checker)):
            self.pins += 1
            if int(length) != len(rows):
                self.report(checker, "stale", source, f"pinned {int(length)} rows, current {len(rows)}")

    def helper_paths(self, source):
        """Collect the directories that a package check and the graph check beside it define."""
        names = {"siblings": PACKAGES}
        for path in (str(PurePosixPath(source).with_name("check_graph.py")), source):
            if path not in self.entries:
                continue
            names["__file__"] = PurePosixPath(path)
            for node in self.parse(path).body:
                if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                    try:
                        names[node.targets[0].id] = resolve(node.value, names)
                    except NoPins:
                        continue
        return names

    def helpers(self, source):
        """Compare the SHA-256 pins of the helper scripts that a package check loads."""
        tree = self.parse(source)
        names = self.helper_paths(source)
        pins = []
        if assignments(tree, "PINS"):
            base = names["PACKAGES"] if "PACKAGES" in names else names["SIBLING"]
            pins += [(base / path, pin) for path, pin in ast.literal_eval(assigned(tree, "PINS")).items()]
        for call in calls(tree, "exact_module"):
            # Without a literal pin the helper is either unpinned or read from PINS.
            if len(call.args) < 3 or isinstance(call.args[2], ast.Subscript):
                continue
            pin = call.args[2]
            if isinstance(pin, ast.Name):
                pin = assigned(tree, pin.id)
            pins.append((resolve(call.args[1], names), ast.literal_eval(pin)))
        for path, pin in pins:
            self.digest(source, str(path), pin)

    def log_helper(self, source):
        """Compare both pins of the log helper: as stored and after its documented renaming."""
        tree = self.parse(source)
        uses = calls(tree, "specialized_logs")
        if len(uses) != 1:
            raise NoPins("expected one call of specialized_logs")
        path = str(resolve(uses[0].args[0], self.helper_paths(source)))
        self.digest(source, path, ast.literal_eval(assigned(tree, "LOGS_SHA")))

        functions = [
            node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "specialized_logs"
        ]
        if len(functions) != 1:
            raise NoPins("expected one definition of specialized_logs")
        renames = []
        node = assigned(functions[0], "changed")
        while isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "replace":
            renames.insert(0, [ast.literal_eval(argument) for argument in node.args])
            node = node.func.value
        if not renames:
            raise NoPins("specialized_logs renames nothing")

        def specialized():
            data = self.read(path)
            for old, new in renames:
                data = data.replace(old, new)
            return sha256(data)

        self.identity(source, path, ast.literal_eval(assigned(tree, "SPECIALIZED_LOGS_SHA")), specialized)

    def jose_lists(self, source):
        self.names(source, "FANG_SOURCE_PATHS", self.load(source)["FANG_SOURCE_PATHS"], ("src/",), ".rt")
        tree = self.parse(source)
        for name, directory, prefixes in (
            ("fang_specs", "specs/", ("specs/", "lemmas/")),
            ("fang_proofs", "proofs/", ("proofs/",)),
        ):
            match assigned(tree, name):
                case ast.Call(args=[ast.GeneratorExp(elt=prefix, generators=[ast.comprehension(iter=listed)])]) if (
                    directory in [getattr(node, "value", None) for node in ast.walk(prefix)]
                ):
                    paths = [directory + file for file in ast.literal_eval(listed)]
                    self.names(source, name, paths, prefixes, ".antt")
                case _:
                    raise NoPins(f"{name} is not a list of files in {directory}")

    def readiness_lists(self, source):
        rules = self.load(source)
        self.names(source, "CONTRACT_SPEC_PATHS", rules["CONTRACT_SPEC_PATHS"], ("specs/", "lemmas/"), ".antt")
        self.names(source, "LOCAL_PROOF_PATHS", rules["LOCAL_PROOF_PATHS"], ("proofs/",), ".antt")
        # This check requires only some sources as inputs, so a new source does not make it stale.
        self.names(source, "FANG_SOURCE_PATHS", rules["FANG_SOURCE_PATHS"], ("src/",), ".rt", complete=False)

    def proof_cache(self, source):
        """Compare the sources that the cache pilot checks against a blob or exact bytes."""
        tree = self.parse(source)
        blobs = 0
        for node in ast.walk(tree):
            match node:
                case ast.Compare(
                    left=ast.Call(
                        func=ast.Name(id="blob"),
                        args=[ast.Call(func=ast.Name(id="checked_source"), args=[ast.Constant(value=path)])],
                    ),
                    ops=[ast.Eq()],
                    comparators=[ast.Name(id=name)],
                ):
                    self.blob(source, path, ast.literal_eval(assigned(tree, name)))
                    blobs += 1
                case ast.Compare(
                    left=ast.Call(func=ast.Name(id="checked_source"), args=[ast.Constant(value=path)]),
                    ops=[ast.Eq()],
                    comparators=[ast.Constant(value=bytes(data))],
                ):
                    self.digest(source, path, sha256(data))
        if not blobs:
            raise NoPins("no source is compared with a pinned blob")

    def impact_anchors(self, source):
        policy = self.load(source)
        if not policy["ANCHORS"]:
            raise NoPins("ANCHORS is empty")
        actual = {path: entry for path, entry in self.entries.items() if policy["anchor_path"](path)}
        self.identities(source, policy["ANCHORS"], actual)

    def strict_inputs(self, source):
        rules = self.load(source)
        if not rules["FANG_FIXED"]:
            raise NoPins("FANG_FIXED is empty")
        for path, blob in rules["FANG_FIXED"].items():
            self.blob(source, path, blob)
        self.digest(source, "benchmarks/strict_logic_inventory.json", rules["LOGIC_DATA_SHA256"])

        # The index holds no tree objects. The check requires a flat directory, so one level is enough.
        client = "benchmarks/client/"
        files = {path.removeprefix(client): entry for path, entry in self.entries.items() if path.startswith(client)}
        content = b"".join(
            f"{mode} {name}\0".encode() + bytes.fromhex(blob) for name, (mode, blob) in sorted(files.items())
        )
        current = hashlib.sha1(f"tree {len(content)}\0".encode() + content).hexdigest()
        self.pins += 1
        if current != rules["CLIENT_TREE"]:
            self.report(source, "stale", client, f"pinned {rules['CLIENT_TREE']}, current {current}")

    def cover(self, source, reader):
        """Run one reader. Anything that prevents it from reading pins is a finding."""
        before = self.pins
        try:
            reader(source)
        except KeyError as error:
            self.report(source, "no pins", source, f"{error} is not defined")
        except (Exception, SystemExit) as error:
            self.report(source, "no pins", source, str(error) or type(error).__name__)
        else:
            if self.pins == before:
                self.report(source, "no pins", source, "nothing to compare")

    def run(self):
        found = {path for path in self.entries if PurePosixPath(path).match("packages/*/ci/dependency-roster.json")}
        for source in sorted(ROSTERS | found):
            self.cover(source, self.roster)
        loaders = {
            path
            for path in self.entries
            if PurePosixPath(path).match("packages/*/ci/*.py") and b"exact_module(" in self.read(path)
        }
        for source in sorted(HELPERS | loaders):
            self.cover(source, self.helpers)
        for source in sorted(LOG_HELPERS):
            self.cover(source, self.log_helper)
        self.cover("packages/fang-jose/ci/check_verdict.py", self.jose_lists)
        self.cover("tests/readiness_identity/check_proofs.py", self.readiness_lists)
        self.cover("scripts/ci-standard-proof-cache.py", self.proof_cache)
        self.cover("scripts/ci-impact.py", self.impact_anchors)
        self.cover("benchmarks/strict_build_inputs.py", self.strict_inputs)


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parents[1]).resolve()
    sys.dont_write_bytecode = True
    check = Check(root)
    check.run()
    if check.git("diff", "--name-only"):
        print("Note: unstaged changes are not compared. Stage them first.", file=sys.stderr)
    for finding in check.findings:
        print(finding)
    if check.findings:
        sys.exit(f"{len(check.findings)} findings in {check.pins} pins. Review each change and refresh its pin with it.")
    print(f"All {check.pins} pins match")


if __name__ == "__main__":
    main()

"""Exercise the pinned file checker against a small repository with matching pins."""

import hashlib
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


CHECKER = Path(__file__).with_name("check-pinned-files.py").resolve()
STORE = "packages/fang-session-store"
POSTGRES = "packages/fang-session-store-postgres"
OPERATIONS = "packages/fang-session-store-postgres-ops"
JOSE = "packages/fang-jose/ci/check_verdict.py"
READINESS = "tests/readiness_identity/check_proofs.py"
CACHE = "scripts/ci-standard-proof-cache.py"
IMPACT = "scripts/ci-impact.py"
STRICT = "benchmarks/strict_build_inputs.py"
WORKERS = 4


def blob(text):
    data = text.encode()
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def sha256(text):
    return hashlib.sha256(text.encode()).hexdigest()


def repository():
    """Return the files of a repository in which every pin matches."""
    files = {
        "MODULE.bazel": 'module(name = "fang")\n',
        "BUILD.bazel": "# build\n",
        "src/lib.rt": "// lib\n",
        "src/pool.rt": "// pool\n",
        "specs/Lib.antt": "-- specs\n",
        "proofs/Lib.antt": "-- proofs\n",
        "benchmarks/strict_logic_inventory.json": "{}\n",
        "benchmarks/client/main.c": "int main(void) { return 0; }\n",
        "packages/fang-session/ci/materialize.py": "# material\n",
        "packages/fang-session/src/lib.rt": "// session\n",
        "packages/fang-session/README.md": "# Not selected\n",
        f"{STORE}/ci/check_logs.py": 'NAME = "fang_session_store"\n',
    }

    def rows(*paths):
        listed = [{"path": path, "mode": "100644", "sha": blob(files[path])} for path in paths]
        return json.dumps({"schema": 1, "rows": listed}, indent=2) + "\n"

    material = sha256(files["packages/fang-session/ci/materialize.py"])
    files[f"{STORE}/ci/check_graph.py"] = f"""
from pathlib import Path
HERE = Path(__file__).resolve().parent
SIBLING = HERE.parent.parent / "fang-session" / "ci"
PINS = {{"materialize.py": "{material}"}}
"""
    files[f"{STORE}/ci/materialize.py"] = f"""
def validate(graph):
    graph.exact_module("material", graph.SIBLING/"materialize.py", "{material}")
"""
    rule = 'def selected_pin(path):\n    return path.endswith((".rt", "ci/materialize.py"))\n'
    session = ("packages/fang-session/ci/materialize.py", "packages/fang-session/src/lib.rt")
    files[f"{STORE}/ci/dependency-roster.json"] = rows(*session)
    files[f"{STORE}/ci/check_hosted.py"] = f"""
PACKAGES = ("fang-session-store", "fang-session")
{rule}
def tracked(manifest):
    return len(manifest["rows"])==2

def material(graph):
    graph.exact_module("material", graph.HERE.parent.parent/"fang-session"/"ci"/"materialize.py", "{material}")
"""
    logs = files[f"{STORE}/ci/check_logs.py"]
    for package in (POSTGRES, OPERATIONS):
        name = package.removeprefix("packages/").replace("-", "_")
        files[f"{package}/ci/check_authority_graph.py"] = f"""
from pathlib import Path
PACKAGES = Path(__file__).resolve().parent.parent.parent
PINS = {{"fang-session/ci/materialize.py": "{material}"}}
raise AssertionError("the checker must not run this file")
"""
        files[f"{package}/ci/dependency-roster.json"] = rows(*session)
        files[f"{package}/ci/check_hosted.py"] = f"""
PKGS = ("fang-session",)
HELPER_SHA = "{sha256(files[f'{STORE}/ci/check_hosted.py'])}"
LOGS_SHA = "{sha256(logs)}"
SPECIALIZED_LOGS_SHA = "{sha256(logs.replace('fang_session_store', name))}"
{rule}
def specialized_logs(path):
    changed = path.read_bytes().replace(b"fang_session_store", b"{name}")
    return changed

def main(work, graph):
    changed = None
    siblings = work.parent
    specialized_logs(siblings/"fang-session-store/ci/check_logs.py")
    exact_module("graph", work/"ci/check_authority_graph.py")
    exact_module("helper", siblings/"fang-session-store/ci/check_hosted.py", HELPER_SHA)
    exact_module("material", siblings/"fang-session/ci/materialize.py", graph.PINS["fang-session/ci/materialize.py"])
"""
    files[JOSE] = """
FANG_SOURCE_PATHS = ["src/lib.rt", "src/pool.rt"]

def check(fang_root):
    fang_specs = tuple(fang_root + "specs/" + name for name in ("Lib.antt",))
    fang_proofs = tuple(fang_root + "proofs/" + name for name in ("Lib.antt",))
"""
    files[READINESS] = """
CONTRACT_SPEC_PATHS = ("specs/Lib.antt",)
LOCAL_PROOF_PATHS = ("proofs/Lib.antt",)
FANG_SOURCE_PATHS = ("src/lib.rt",)
"""
    files[CACHE] = f"""
ROOT_MODULE = "{blob(files['MODULE.bazel'])}"

def select():
    require(checked_source("BUILD.bazel") == b"# build\\n" and blob(checked_source("MODULE.bazel")) == ROOT_MODULE)
"""
    files[IMPACT] = f"""
ANCHORS = {{"MODULE.bazel": ("100644", "{blob(files['MODULE.bazel'])}"),
           "BUILD.bazel": ("100644", "{blob(files['BUILD.bazel'])}")}}

def anchor_path(path):
    return path.endswith(".bazel")
"""
    client = b"100644 main.c\0" + bytes.fromhex(blob(files["benchmarks/client/main.c"]))
    files[STRICT] = f"""
FANG_FIXED = {{"MODULE.bazel": "{blob(files['MODULE.bazel'])}"}}
CLIENT_TREE = "{hashlib.sha1(f'tree {len(client)}'.encode() + bytes(1) + client).hexdigest()}"
LOGIC_DATA_SHA256 = "{sha256(files['benchmarks/strict_logic_inventory.json'])}"
"""
    return files


def findings(files, executable=()):
    """Return the file, kind and named path of each finding, and the exit status."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for path, text in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes(text.encode())
        subprocess.check_call(["git", "init", "-q", "--template="], cwd=root)
        subprocess.check_call(["git", "-c", "core.autocrlf=false", "add", "--all"], cwd=root)
        for path in executable:
            subprocess.check_call(["git", "update-index", "--chmod=+x", path], cwd=root)
        before = subprocess.check_output(["git", "ls-files", "--stage"], cwd=root)
        result = subprocess.run([sys.executable, "-I", CHECKER, root], capture_output=True, text=True)
        assert subprocess.check_output(["git", "ls-files", "--stage"], cwd=root) == before
        for path, text in files.items():
            assert (root / path).read_bytes() == text.encode(), path
        untracked = ["git", "status", "--porcelain", "--untracked-files=all"]
        assert "??" not in subprocess.check_output(untracked, cwd=root, text=True)
    lines = [line.split(": ", 2) for line in result.stdout.splitlines()]
    if result.returncode == 0:
        assert len(lines) == 1 and lines[0][0].startswith("All "), result.stdout
        return set()
    assert result.returncode == 1 and lines, result.stderr
    return {(source, kind, rest.split(" (")[0]) for source, kind, rest in lines}


def rosters(kind, path):
    return {(f"{package}/ci/dependency-roster.json", kind, path) for package in (STORE, POSTGRES, OPERATIONS)}


cases = []


def expect(name, wanted, change=None, remove=None, executable=(), **replaced):
    files = repository()
    for path, text in (change or {}).items():
        files[path] = text
    if remove:
        del files[remove]
    if replaced:
        path, old, new = replaced["path"], replaced["old"], replaced["new"]
        assert old in files[path], (name, old)
        files[path] = files[path].replace(old, new)
    cases.append((name, files, executable, lambda actual: actual == wanted))


session_source = "packages/fang-session/src/lib.rt"
material = "packages/fang-session/ci/materialize.py"
material_pins = {
    f"{STORE}/ci/check_graph.py",
    f"{STORE}/ci/check_hosted.py",
    f"{STORE}/ci/materialize.py",
    f"{POSTGRES}/ci/check_authority_graph.py",
    f"{OPERATIONS}/ci/check_authority_graph.py",
}
module_pins = {CACHE, IMPACT, STRICT}

expect("match", set())
expect("unselected content", set(), change={"packages/fang-session/README.md": "# Changed\n"})

expect("changed roster content", rosters("stale", session_source), change={session_source: "// changed\n"})
expect(
    "changed helper content",
    rosters("stale", material) | {(source, "stale", material) for source in material_pins},
    change={material: "# changed\n"},
)
expect(
    "changed root module",
    {(source, "stale", "MODULE.bazel") for source in module_pins},
    change={"MODULE.bazel": 'module(name = "fang", version = "1.0.0")\n'},
)
expect(
    "changed exact bytes",
    {(CACHE, "stale", "BUILD.bazel"), (IMPACT, "stale", "BUILD.bazel")},
    change={"BUILD.bazel": "# changed\n"},
)
expect(
    "changed log helper",
    {(f"{package}/ci/check_hosted.py", "stale", f"{STORE}/ci/check_logs.py") for package in (POSTGRES, OPERATIONS)},
    change={f"{STORE}/ci/check_logs.py": 'NAME = "fang_session_store"  # changed\n'},
)
expect(
    "changed specialization only",
    {(f"{POSTGRES}/ci/check_hosted.py", "stale", f"{STORE}/ci/check_logs.py")},
    path=f"{POSTGRES}/ci/check_hosted.py",
    old='b"fang_session_store_postgres"',
    new='b"fang_session_store_other"',
)
expect(
    "changed strict inputs",
    {(STRICT, "stale", "benchmarks/client/"), (STRICT, "stale", "benchmarks/strict_logic_inventory.json")},
    change={"benchmarks/client/util.c": "\n", "benchmarks/strict_logic_inventory.json": "[]\n"},
)

expect("changed roster mode", rosters("stale", session_source), executable=[session_source])
expect("changed anchor mode", {(IMPACT, "stale", "BUILD.bazel")}, executable=["BUILD.bazel"])

expect("deleted roster file", rosters("extra", session_source), remove=session_source)
expect(
    "deleted helper",
    rosters("extra", material) | {(source, "extra", material) for source in material_pins},
    remove=material,
)
expect(
    "deleted module", {(source, "extra", "MODULE.bazel") for source in module_pins}, remove="MODULE.bazel"
)
expect("deleted source", {(JOSE, "extra", "src/lib.rt"), (READINESS, "extra", "src/lib.rt")}, remove="src/lib.rt")
expect(
    "deleted proof", {(JOSE, "extra", "proofs/Lib.antt"), (READINESS, "extra", "proofs/Lib.antt")},
    remove="proofs/Lib.antt",
)

# The readiness check names only the sources it needs, so a new source concerns only the JWT check.
expect("added source", {(JOSE, "missing", "src/new.rt")}, change={"src/new.rt": "// new\n"})
for directory in ("specs", "proofs", "lemmas"):
    path = f"{directory}/New.antt"
    expect(f"added {directory}", {(JOSE, "missing", path), (READINESS, "missing", path)}, change={path: "-- new\n"})
added = "packages/fang-session/src/new.rt"
expect("added roster source", rosters("missing", added), change={added: "// new\n"})
expect("added anchor", {(IMPACT, "missing", "tools/BUILD.bazel")}, change={"tools/BUILD.bazel": "\n"})

graph = json.loads(repository()[f"{STORE}/ci/dependency-roster.json"])
graph["rows"].append({"path": "packages/fang-session/README.md", "mode": "100644", "sha": "0" * 40})
expect(
    "roster names an unselected file",
    {
        (f"{STORE}/ci/dependency-roster.json", "extra", "packages/fang-session/README.md"),
        (f"{STORE}/ci/check_hosted.py", "stale", f"{STORE}/ci/dependency-roster.json"),
    },
    change={f"{STORE}/ci/dependency-roster.json": json.dumps(graph)},
)

# Each pin is found by its name or its form. Losing either one must fail instead of checking less.
renamed = [
    (f"{STORE}/ci/check_graph.py", "PINS", "HELPERS"),
    (f"{STORE}/ci/materialize.py", "exact_module", "load"),
    (f"{STORE}/ci/check_hosted.py", "exact_module", "load"),
    (f"{POSTGRES}/ci/check_authority_graph.py", "PINS", "HELPERS"),
    (f"{POSTGRES}/ci/check_hosted.py", "HELPER_SHA = ", "OTHER_SHA = "),
    (f"{POSTGRES}/ci/check_hosted.py", "SPECIALIZED_LOGS_SHA", "OTHER_SHA"),
    (f"{POSTGRES}/ci/check_hosted.py", "specialized_logs", "renamed_logs"),
    (JOSE, "FANG_SOURCE_PATHS", "SOURCES"),
    (JOSE, "fang_specs", "specs"),
    (JOSE, '"proofs/"', '"other/"'),
    (READINESS, "CONTRACT_SPEC_PATHS", "SPECS"),
    (READINESS, "LOCAL_PROOF_PATHS", "PROOFS"),
    (READINESS, "FANG_SOURCE_PATHS", "SOURCES"),
    (CACHE, "blob(", "digest("),
    (IMPACT, "ANCHORS", "FILES"),
    (IMPACT, "anchor_path", "selected"),
    (STRICT, "FANG_FIXED", "FIXED"),
    (STRICT, "CLIENT_TREE", "TREE"),
    (STRICT, "LOGIC_DATA_SHA256", "LOGIC"),
]
for path, old, new in renamed:
    files = repository()
    assert old in files[path], (path, old)
    files[path] = files[path].replace(old, new)
    lost = (path, "no pins", path)
    cases.append((f"{path} without {old}", files, (), lambda actual, lost=lost: lost in actual))

for path in (
    *(f"{package}/ci/dependency-roster.json" for package in (STORE, POSTGRES, OPERATIONS)),
    f"{OPERATIONS}/ci/check_authority_graph.py",
    JOSE, READINESS, CACHE, IMPACT, STRICT,
):
    expect(f"deleted {path}", {(path, "no pins", path)}, remove=path)
    expect(f"empty {path}", {(path, "no pins", path)}, change={path: ""})



def run(case):
    name, files, executable, accepted = case
    actual = findings(files, executable)
    assert accepted(actual), (name, sorted(actual))


# Every case has its own repository, so the cases can run at the same time.
with ThreadPoolExecutor(WORKERS) as executor:
    list(executor.map(run, cases))
print(f"All {len(cases)} pinned file fixtures passed")

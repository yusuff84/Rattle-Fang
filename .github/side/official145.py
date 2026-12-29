"""The rate matrix of benchmarks/run.py with several Fang binaries. Arguments: directory with the binaries, output directory, placement, repetitions, number of this runner."""
import hashlib, importlib.util, json, os, shutil, sys
from pathlib import Path

if not hasattr(hashlib, "file_digest"):  # Python 3.10 of Ubuntu 22.04 does not have it.
    hashlib.file_digest = lambda file, name: hashlib.new(name, file.read())

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g

root = Path(__file__).resolve().parents[2] / "benchmarks"
spec = importlib.util.spec_from_file_location("run", root / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)

RATED = {"single": ("base", "due", "single", "pace", "late7", "fair", "duefair", "axum"), "split": ("base", "due", "pace", "late7", "fair", "axum"), "shared": ("base", "due", "copy", "fair", "duefair", "axum")}
CALIBRATED = ("base", "axum", "gin")  # As in the matrix, the slowest server sets the rate of a cell.


def compact(row):
    """The values of the published matrix, without the raw times."""
    m = row["measurement"]
    result = dict(server=row["framework"], clients=row["clients"], repetition=row["repetition"], status=row["status"], reason=row["reason"],
                  place=row["diagnostic"]["placement"], share=row["diagnostic"].get("offered_share"), rate=row["diagnostic"].get("rate"))
    if not m or m["status"] != "passed":
        return result
    result.update({f"{name.replace('.', '_')}_ms": value for name, value in m["latency_ms"].items()}, rps=m["requests_per_second"],
                  errors=m["errors"] + m["unattempted"], load=m.get("load"))
    result.update({name: value for name, value in run.latency_metrics(row).items() if name.startswith("server_") or name.startswith("client_")})
    return result


def measure(case, binaries, output, env):
    """One sample of the harness. Its raw times take several megabytes, so only the values stay."""
    # A new copy of the file, as in gap_common.
    fresh = output / "server"
    shutil.copyfile(binaries[case[0]], fresh)
    fresh.chmod(0o755)
    row = run.sample(*case[:5], {**binaries, case[0]: fresh}, output, env, case[5])
    fresh.unlink()
    shutil.rmtree(output / row["logs"])
    return row


def balanced_cases(names, places, capacities, runner):
    """The cases of the matrix, but with a balanced order of the servers in each cell."""
    cases = list(run.rate_cases(names, places, capacities))
    for number, begin in enumerate(range(0, len(cases), len(names))):
        cell = {case[0]: case for case in cases[begin:begin + len(names)]}
        assert set(cell) == set(names) and len({(case[2], case[4], str(case[5])) for case in cell.values()}) == 1
        cells = len(cases) // len(names) // run.RATE_REPETITIONS
        for name in g.balanced(names, runner * run.RATE_REPETITIONS + number // cells + number % cells):
            yield cell[name]


def main():
    bin_dir, output, placement = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), sys.argv[3]
    run.RATE_REPETITIONS = int(sys.argv[4])
    output.mkdir(parents=True, exist_ok=True)
    binaries = {name: bin_dir / name for name in dict.fromkeys((*RATED[placement], *CALIBRATED, "client"))}
    cpus = sorted(os.sched_getaffinity(0))
    env = dict(os.environ, GOMAXPROCS=str(len(cpus)))
    places = {placement: run.placements(cpus)[placement]}
    print(json.dumps(dict(kind="places", places=places, binaries={name: value["sha256"] for name, value in run.binary_identity(binaries).items()})), flush=True)
    calibration = []
    for case in run.rate_calibrations(CALIBRATED, places):
        row = measure(case, binaries, output, env)
        print(json.dumps(dict(kind="calibration", **compact(row))), flush=True)
        if row["status"] != "passed":
            return 1
        calibration.append(row)
    capacities = run.rate_capacities(calibration)
    failed = False
    for case in balanced_cases(RATED[placement], places, capacities, int(sys.argv[5])):
        row = measure(case, binaries, output, env)
        failed = failed or row["status"] != "passed"
        print(json.dumps(dict(kind="rated", **compact(row))), flush=True)
    return 1 if failed else 0


sys.exit(main())

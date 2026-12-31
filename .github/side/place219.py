"""Does Linux leave a woken server thread on a busy CPU while the other CPU of the server is free, and does this cost time? One factor changes: the kernel feature
SIS_UTIL, which stops the search for a free CPU when the CPUs that share a cache are busy. The programs, the load and the tracer are those of wake218.py.
Arguments: directory with the binaries, output directory, repetitions, number of this runner, servers, cells."""
import json, os, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wake218 as wake
import apart, run

FEATURES = Path("/sys/kernel/debug/sched/features")


def feature(name, on):
    subprocess.run(["sudo", "sh", "-c", f"echo {'' if on else 'NO_'}{name} > {FEATURES}"], check=True)


def main():
    bin_dir, output, repetitions, runner = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), int(sys.argv[3]), int(sys.argv[4])
    arms, cells = sys.argv[5].split(","), sys.argv[6].split(",")
    print("features " + subprocess.run(["sudo", "cat", str(FEATURES)], capture_output=True, text=True, check=True).stdout.strip(), flush=True)
    output.mkdir(parents=True, exist_ok=True)
    run.request_phase = wake.traced_phase
    binaries = {name: bin_dir / name for name in (*arms, "client", "tracer")}
    places, env = apart.placements(sorted(os.sched_getaffinity(0))), dict(os.environ)

    def options(kind, polls, **rest):
        return dict(apart.options(places, wake.SERVER_CPUS, kind, wake.CLIENTS, **rest), spin=polls)

    found = {"fang": [], "axum": []}
    for repetition in range(1, apart.CALIBRATIONS + 1):
        for arm in list(found)[::1 if repetition % 2 else -1]:
            row = wake.take(arm, "calibration", repetition, options("calibration", True), binaries, output, env, False)
            print(json.dumps(dict(kind="calibration", **row)), flush=True)
            found[arm].append(row["rps"])
    capacity, failed = min(statistics.median(values) for values in found.values()), 0
    treatments = [(arm, search, traced) for arm in arms for search in (False, True) for traced in (False, True)]
    for repetition in range(1, repetitions + 1):
        for number, cell in enumerate(cells):
            share, polls = int(cell[:-1]), cell[-1] == "s"
            for arm, search, traced in wake.balanced(treatments, runner * repetitions + repetition + number):
                feature("SIS_UTIL", not search)
                kind = f"{'traced' if traced else 'plain'}-{'search' if search else 'usual'}-{cell}"
                row = wake.take(arm, cell, repetition, options(kind, polls, offered_share=share, rate=int(capacity * share / 100)), binaries, output, env, traced)
                failed += row["status"] != "passed"
                print(json.dumps(dict(kind="sample", search=search, **row)), flush=True)
    feature("SIS_UTIL", True)
    print(json.dumps(dict(kind="end", failed=failed)), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

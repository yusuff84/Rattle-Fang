"""Compare the servers in all 12 cells of benchmarks/apart.py with even reconnects and a client that never sleeps.

Every kind of server has a second copy, so each cell shows what two identical servers differ by in it.
Arguments: directory with the binaries, output directory, placement, repetitions, number of this runner."""
import json, os, statistics, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "benchmarks"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import apart
import apart175 as shared
import exact176
import run

# `same`, `copy`, `twin` and `again` are copies of the server before them.
ARMS = {"apart": ("base", "same", "due", "single", "both", "twin", "axum", "again"), "split": ("base", "same", "due", "copy", "both", "twin", "axum", "again")}


def main():
    bin_dir, output, placement, repetitions, runner = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
    output.mkdir(parents=True, exist_ok=True)
    arms = ARMS[placement]
    binaries = {name: bin_dir / name for name in (*arms, "client", "exact")}
    cpus = sorted(os.sched_getaffinity(0))
    split = run.placements(cpus)["split"]
    places = {"apart": apart.placement(cpus), "split": {"server": split["server"], "idle": [], "client": split["client"]}}[placement]
    env = dict(os.environ, GOMAXPROCS=str(len(cpus)))
    print(json.dumps(dict(kind="places", placement=placement, places=places,
                          binaries={name: value["sha256"] for name, value in run.binary_identity(binaries).items()})), flush=True)
    found = {}
    for repetition in range(1, apart.CALIBRATIONS + 1):
        for clients in apart.CLIENTS:
            for arm in shared.CALIBRATED if repetition % 2 else shared.CALIBRATED[::-1]:
                row = shared.take(arm, clients, repetition, shared.options(placement, places, "calibration", clients), binaries, output, env)
                print(json.dumps(dict(kind="calibration", **row)), flush=True)
                if row["status"] != "passed":
                    return 1
                found.setdefault(clients, {}).setdefault(arm, []).append(row["rps"])
    capacities = {clients: min(statistics.median(values) for values in by_arm.values()) for clients, by_arm in found.items()}
    cells, failed = [(clients, share) for clients in apart.CLIENTS for share in apart.SHARES], 0
    for repetition in range(repetitions):
        for number, (clients, share) in enumerate(cells):
            rate = int(capacities[clients] * share / 100)
            for arm in shared.balanced(arms, runner * repetitions + repetition + number):
                try:
                    row = dict(status="passed", **exact176.exact(arm, clients, rate, True, places, binaries, output, is_even=True))
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                    failed, row = failed + 1, dict(status="failed", reason=str(error)[:300], server=arm, clients=clients)
                print(json.dumps(dict(kind="even", rule="even", repetition=repetition + 1, share=share, **row)), flush=True)
    print(json.dumps(dict(kind="end", failed=failed)), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

"""Pull request 552 against its base on disjoint CPUs at the rates of the matrix. Two copies of each binary show the noise."""
import importlib.util, json, os, shutil, sys
from pathlib import Path

root = Path(__file__).resolve().parents[2] / "benchmarks"
spec = importlib.util.spec_from_file_location("run", root / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)

ARMS = ("base", "due", "base2", "due2")
# Every arm follows every other one equally often.
ORDERS = ((0, 1, 2, 3), (1, 3, 0, 2), (2, 0, 3, 1), (3, 2, 1, 0))
CALIBRATED = ("base", "axum")


def compact(row):
    m = row["measurement"]
    result = dict(server=row["framework"], clients=row["clients"], repetition=row["repetition"], status=row["status"], reason=row["reason"],
                  place=row["diagnostic"]["placement"], share=row["diagnostic"].get("offered_share"), rate=row["diagnostic"].get("rate"))
    if not m or m["status"] != "passed":
        return result
    result.update({f"{name.replace('.', '_')}_ms": value for name, value in m["latency_ms"].items()}, rps=m["requests_per_second"],
                  errors=m["errors"] + m["unattempted"], load=m.get("load"))
    result.update({name: value for name, value in run.latency_metrics(row).items() if name.startswith("server_") or name.startswith("client_")})
    return result


def main():
    bin_dir, output, repetitions = Path(sys.argv[1]).resolve(), Path(sys.argv[2]), int(sys.argv[3])
    output.mkdir(parents=True, exist_ok=True)
    run.RATE_CLIENTS = (256, 1024)
    binaries = {name: bin_dir / name for name in (*ARMS, "axum", "client")}
    cpus = sorted(os.sched_getaffinity(0))
    env = dict(os.environ, GOMAXPROCS=str(len(cpus)))
    places = {"split": run.placements(cpus)["split"]}
    print(json.dumps(dict(kind="places", places=places, binaries={name: value["sha256"] for name, value in run.binary_identity(binaries).items()})), flush=True)

    def measure(case):
        row = run.sample(*case[:5], binaries, output, env, case[5])
        shutil.rmtree(output / row["logs"])
        return row

    calibration = []
    for case in run.rate_calibrations(CALIBRATED, places):
        row = measure(case)
        print(json.dumps(dict(kind="calibration", **compact(row))), flush=True)
        if row["status"] != "passed":
            return 1
        calibration.append(row)
    capacities = run.rate_capacities(calibration)
    failed = False
    for repetition in range(1, repetitions + 1):
        arms = [ARMS[i] for i in ORDERS[repetition % 4]]
        for clients in run.RATE_CLIENTS:
            for share in run.RATE_SHARES:
                for arm in arms:
                    options = run.rate_options(places, "split", f"rate-{share}", offered_share=share, rate=int(capacities["split", clients] * share / 100))
                    row = measure((arm, "plaintext", clients, "keep-alive", repetition, options))
                    failed = failed or row["status"] != "passed"
                    print(json.dumps(dict(kind="rated", **compact(row))), flush=True)
    return 1 if failed else 0


sys.exit(main())

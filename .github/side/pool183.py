"""Pool the results of benchmarks/apart.py from several runners of one workflow run, with its own summary and checks.

`apart.py pool` accepts one result for each workflow run. Here every result comes from its own runner of the same run, so this script
checks the runners by their job instead. Arguments: directory with one directory for each job, names of the compared servers."""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "benchmarks"))
import apart

root = Path(sys.argv[1])
for name in sys.argv[2:]:
    paths = sorted(root.glob(f"*/out-{name}/apart-results.json"))
    reports = [json.loads(path.read_text()) for path in paths]
    if not reports:
        print(f"# {name}: no result\n")
        continue
    revisions = {(report["metadata"]["fang_commit"], report["metadata"]["client_version"], report["metadata"]["binaries"]["axum"]["sha256"],
                  report["metadata"]["binaries"]["fang"]["sha256"]) for report in reports}
    if len(revisions) != 1 or any(report["matrix"] != "apart" or report["schema_version"] != 3 for report in reports):
        raise ValueError(f"{name}: the results are not from the same servers, client and version of this comparison")
    print(f"# {name}: " + ", ".join(f"{path.parts[-3]} {report['status']} on {report['metadata']['cpu_model']}" for path, report in zip(paths, reports)) + "\n")
    print(apart.summary(reports), flush=True)

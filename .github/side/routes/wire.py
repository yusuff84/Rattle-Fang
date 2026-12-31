"""wire.py server|measure ...: the /plaintext workload against servers that differ in their number of routes."""
import json, os, statistics, sys
from pathlib import Path

root = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(root / "benchmarks"))


def server(source, target):
    text = Path(source).read_text()

    def replace(old, new):
        nonlocal text
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    replace("    let mut mixed = false;\n", "    let mut mixed = false;\n    let mut routes = 2usize;\n")
    replace('        } else if option == b"--mixed" && !mixed {', "".join(
        f'        }} else if option == b"--routes={count}" {{\n            routes = {count};\n' for count in (50, 200, 1000))
        + '        } else if option == b"--mixed" && !mixed {')
    replace("    let router = app.into_router()?;\n", """    for id in 2..routes {
        let mut path = b"/api/v1/item".to_vec();
        path.extend_from_slice(id.to_string().as_bytes());
        app.get(&path, |_, _| Response::text("other"))?;
    }
    let router = app.into_router()?;
""")
    Path(target).write_text(text)


def measure(base, index, client, output):
    import run
    output = Path(output)
    output.mkdir(parents=True)
    binaries = {"client": Path(client).resolve()}
    for arm, source in (("base-a", base), ("base-b", base), ("index", index)):
        binaries[arm] = output / arm
        binaries[arm].write_bytes(Path(source).read_bytes())
        binaries[arm].chmod(0o755)
    env = dict(os.environ)
    rows = []
    plans = [("closed", count, None, 262144) for count in (2, 50, 200, 1000)] + [("rate", count, 15000, 90000) for count in (2, 1000)]
    arms = ["base-a", "base-b", "index"]
    for repetition in range(1, 7):
        order = arms[repetition % 3:] + arms[:repetition % 3]
        if repetition % 2: order.reverse()
        for kind, count, rate, requests in plans:
            for arm in order:
                diagnostic = dict(variant=f"{kind}-{count}", requests=requests // 16 * 16, stagger_ms=0, trace=False,
                                  extended_tail=True, cpus=dict(server=[0, 1], client=[2, 3]),
                                  server_options=[f"--routes={count}"] if count > 2 else [])
                if rate: diagnostic["rate"] = rate
                row = run.sample(arm, "plaintext", 16, "keep-alive", repetition, binaries, output, env, diagnostic)
                phase = row["measurement"] or {}
                rows.append(dict(kind=kind, routes=count, arm=arm, repetition=repetition, status=row["status"], reason=row["reason"],
                    rps=phase.get("requests_per_second"), latency=phase.get("latency_ms"), errors=phase.get("errors"),
                    unattempted=phase.get("unattempted"), client_cpu=phase.get("client_cpu", {}).get("seconds"),
                    elapsed=phase.get("elapsed_seconds"), load=phase.get("load"), rss=row["server_peak_rss_bytes"]["value"],
                    cpu_us=run.server_cpu_us_per_request(phase) if phase.get("server_cpu_window") else None))
                if row["status"] != "passed": print("FAILED", arm, count, row["reason"], flush=True)
        (output / "wire.json").write_text(json.dumps(rows, indent=1))
    print("kind routes metric base-a base-b index | b/a index/base")
    failed = [row for row in rows if row["status"] != "passed"]
    for kind, count, _, _ in plans:
        for name, value in (("rps", lambda r: r["rps"]), ("cpu_us", lambda r: r["cpu_us"]), ("rss", lambda r: r["rss"] / 1024),
                            *((p, lambda r, p=p: r["latency"][p]) for p in ("p50", "p95", "p99", "p99.9"))):
            cells = {arm: [value(r) for r in rows if (r["kind"], r["routes"], r["arm"], r["status"]) == (kind, count, arm, "passed")] for arm in arms}
            if not all(cells.values()): continue
            a, b, i = (statistics.median(cells[arm]) for arm in arms)
            print(kind, count, name, *(f"{x:.3f}" for x in (a, b, i)), "|", f"{b / a - 1:+.1%} {2 * i / (a + b) - 1:+.1%}")
    print(len(rows), "samples,", len(failed), "failed")
    return bool(failed)


if __name__ == "__main__":
    sys.exit(dict(server=server, measure=measure)[sys.argv[1]](*sys.argv[2:]))

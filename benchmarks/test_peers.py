import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fixture_contract
import peers
import run


PLACES = {name: {"server": [0, 1], "client": [2, 3]} for name in ("shared", "split", "single")}
BASE = {"requests_per_second": 1000.0, "p50_ms": 1.0, "p95_ms": 2.0, "p99_ms": 3.0, "p99.9_ms": 4.0,
        "server_cpu_us_per_request": 10.0, "client_cpu_us_per_request": 10.0, "server_peak_rss_mib": 20.0,
        "server_pss_after_mib": 18.0, "server_threads_after": 8}


def row(arm, cell, repetition, status="passed", **factors):
    values = {name: value * factors.get(name, 1) for name, value in BASE.items()}
    result = dict(kind="compared", arm=arm, cell=list(cell), repetition=repetition, rate=None, logs=f"{arm}-{repetition}",
                  status=status, reason=None if status == "passed" else "broken")
    if cell[-1]:
        values["achieved_ratio"] = 1.0
        result.update(rate_met=True, client_limits=[])
    return dict(result, values=values, successes=65536, connections=4096) if status == "passed" else result


def report(runner, factors=lambda arm, runner: {}, cells=(peers.CLOSED_CELLS[0], peers.RATED_CELLS[0])):
    return dict(schema_version=1, matrix="peers", peer="fiber", runner=runner, commit="a" * 40, binaries={}, status="passed",
                metadata=dict(cpu_model=f"cpu {runner % 2}", client_version="client 2"),
                samples=[row(arm, cell, repetition, **factors(arm, runner))
                         for cell in cells for repetition in (1, 2) for arm in peers.arms("fiber")])


class Cases(unittest.TestCase):
    def test_each_repetition_runs_every_server_once_in_every_cell(self):
        found = list(peers.cases("fiber", 1, PLACES, 2, 50000.0))
        cells = len(peers.CLOSED_CELLS + peers.RATED_CELLS)
        self.assertEqual(len(found), 2 * cells * 5)
        for start in range(0, len(found), 5):
            block = found[start:start + 5]
            self.assertEqual({case[0] for case in block}, {"fang", "gin", "axum", "fiber", "fiber-copy"})
            self.assertEqual(len({case[1:3] for case in block}), 1)
        names = {(case[3]["variant"], *case[1][1:4], case[2], case[0]) for case in found}
        self.assertEqual(len(names), len(found))  # The harness names the directory of a sample by these values.

    def test_the_order_depends_on_the_runner_and_can_be_repeated(self):
        def orders(runner):
            return [case[0] for case in peers.cases("fiber", runner, PLACES, 1, 50000.0)]
        self.assertEqual(orders(1), orders(1))
        self.assertNotEqual(orders(1), orders(2))

    def test_all_servers_get_the_same_load(self):
        for peer in peers.PEERS:
            for case in [*peers.cases(peer, 1, PLACES, 1, 50000.0), *peers.calibrations(peer, 1, PLACES)]:
                cell, diagnostic = case[1], case[3]
                self.assertEqual(diagnostic["requested_backlog"], 4096)
                self.assertEqual(diagnostic["warmup_requests"] * diagnostic["warmup_rounds"], peers.WARMUP_REQUESTS[peer][cell[2]])
                self.assertEqual(diagnostic["warmup_requests"] % cell[3], 0)
                # The load generator rejects more requests for each client.
                self.assertLessEqual(max(diagnostic["warmup_requests"], diagnostic["requests"]) // cell[3], 4096)
                self.assertEqual(diagnostic["requests"] % cell[3], 0)
                self.assertEqual(diagnostic.get("rate"), {0: None, 50: 25000, 80: 40000}[cell[-1]])
                self.assertEqual(run.server_command("server", diagnostic), ["server"])


class Harness(unittest.TestCase):
    def sample(self, diagnostic):
        with tempfile.TemporaryDirectory() as temp:
            binary = Path(temp) / "server"
            binary.write_bytes(b"x")
            listener = {"identity": run.observed({"send_q": 4096}), "sysctls": {"net/core/somaxconn": run.observed(4096)}}
            with patch("run.subprocess.Popen") as popen, patch("run.await_port", return_value=4096), \
                    patch("run.request_phase", return_value=({"status": "passed"}, None)) as phase, \
                    patch("run.peak_rss", return_value=run.observed(4)), patch("run.listener_context", return_value=listener), \
                    patch("run.process_memory", return_value={"status": run.observed({"Threads": 3})}):
                popen.return_value.wait.return_value = 0
                found = run.sample("fiber", "json", 16, "keep-alive", 1, {"fiber": binary, "client": binary}, Path(temp), {},
                                   diagnostic, {})
            return found, [call.args[4] for call in phase.call_args_list]

    def test_warmup_and_memory_are_options_of_a_sample(self):
        found, counts = self.sample(peers.options("kestrel", PLACES, peers.CLOSED_CELLS[0]))
        self.assertEqual(found["status"], "passed", found["reason"])
        self.assertEqual(counts, [1, *[4096] * 8, peers.REQUESTS // 16])
        self.assertEqual(found["memory_after"]["status"]["value"]["Threads"], 3)
        found, counts = self.sample(dict(variant="other", requests=4096, stagger_ms=0, trace=False))
        self.assertEqual(counts, [1, 64, 256])
        self.assertNotIn("memory_after", found)


class Executables(unittest.TestCase):
    def test_a_server_is_a_file_or_a_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "kestrel-copy").mkdir()
            self.assertEqual(peers.executable(root, "kestrel-copy"), root / "kestrel-copy" / "kestrel")
            self.assertEqual(peers.executable(root, "fiber-copy"), root / "fiber-copy")


class Judgement(unittest.TestCase):
    limit = peers.LIMITS["p99_ms"]

    def interval(self, percent, half, higher=6, runners=6):
        return dict(percent=percent, low=percent - half, high=percent + half, higher=higher, runners=runners)

    def test_a_difference_needs_all_conditions(self):
        quiet = self.interval(0.5, 2)
        for found, same, expected in (
                (self.interval(30, 5), quiet, "higher"),
                (self.interval(-30, 5, higher=0), quiet, "lower"),
                (self.interval(30, 31), quiet, "not shown"),  # The interval includes zero.
                (self.interval(9, 1), quiet, "not shown"),  # Below the floor of 10%.
                (self.interval(14, 1), self.interval(2, 15), "not shown"),  # Inside the change of the two copies.
                (self.interval(30, 5, higher=4), quiet, "not shown"),  # Four of six runners agree.
                (self.interval(90, 5), self.interval(0, 21), "too noisy"),
                (dict(percent=30, higher=1, runners=1), quiet, "one runner"),
                (None, quiet, "one runner")):
            with self.subTest(found=found, same=same):
                self.assertEqual(peers.verdict(found, same, self.limit), expected)

    def test_different_copies_make_a_metric_unusable(self):
        def factors(arm, runner):
            return {"p99_ms": 1.2} if arm == "fiber-copy" else {}
        reports = [report(runner, factors) for runner in range(1, 7)]
        control = peers.copies(reports, "fiber")
        self.assertFalse(control["p99_ms"]["usable"])
        self.assertAlmostEqual(control["p99_ms"]["mean"], 20)
        self.assertTrue(control["requests_per_second"]["usable"])
        self.assertIn("metric not usable", peers.summary(reports))

    def test_the_throughput_of_a_fixed_rate_is_not_compared(self):
        control = peers.copies([report(runner) for runner in range(1, 7)], "fiber")
        self.assertEqual(list(control["requests_per_second"]["cells"]), [peers.CLOSED_CELLS[0]])
        self.assertEqual(len(control["p99_ms"]["cells"]), 2)


class Pool(unittest.TestCase):
    def pool(self, reports):
        with tempfile.TemporaryDirectory() as temp:
            paths = []
            for index, found in enumerate(reports):
                paths.append(Path(temp) / f"{index}.json")
                paths[-1].write_text(json.dumps(found))
            peers.pool(Path(temp) / "pooled.md", paths)
            return (Path(temp) / "pooled.md").read_text()

    def test_shows_a_repeated_difference(self):
        def factors(arm, runner):
            return {"requests_per_second": 1 + runner / 1000, **({"server_peak_rss_mib": 0.25} if arm == "fang" else {})}
        text = self.pool([report(runner, factors) for runner in range(1, 7)])
        self.assertIn("| Fang | Peak RSS | +300.0%", text)
        self.assertIn("6/6 higher | higher |", text)
        self.assertNotIn("This is not a result", text)
        self.assertIn("This is not a result", self.pool([report(1)]))

    def test_lists_failed_samples(self):
        broken = report(1)
        broken["samples"][0] = row("fang", peers.CLOSED_CELLS[0], 1, status="failed")
        self.assertIn("- `fang-1`: broken", self.pool([broken, report(2)]))

    def test_rejects_results_that_do_not_belong_together(self):
        with self.assertRaisesRegex(ValueError, "twice"):
            self.pool([report(1), report(1)])
        for key, value in (("commit", "b" * 40), ("peer", "kestrel"), ("binaries", {"fiber": 1}), ("schema_version", 2)):
            other = copy.deepcopy(report(2))
            other[key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "same servers"):
                self.pool([report(1), other])


class Answers(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    changes = {}

    def log_message(self, *args):
        pass

    def do_GET(self):
        media, body = fixture_contract.ENDPOINTS.get(self.path, ("text/plain", b"missing"))
        known = self.path in fixture_contract.ENDPOINTS
        self.send_response(200 if known else self.changes.get("missing", 404))
        self.send_header("Content-Type", self.changes.get("media", media))
        body = self.changes.get("body", body) if known else body
        self.send_header("Content-Length", str(len(body)))
        if self.changes.get("encoding") and "gzip" in self.headers.get("Accept-Encoding", ""):
            self.send_header("Content-Encoding", "gzip")
        if self.close_connection and self.changes.get("close", True):
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)


class Contract(unittest.TestCase):
    def check(self, **changes):
        handler = type("Changed", (Answers,), {"changes": changes})
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            server.daemon_threads = True
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                return fixture_contract.check_endpoints(server.server_port)
            finally:
                server.shutdown()
                thread.join()

    def test_accepts_the_expected_bytes(self):
        self.assertEqual(set(self.check()), {"/plaintext", "/json"})

    def test_rejects_every_change_of_the_contract(self):
        for changes, message in (
                ({"media": "text/plain"}, "content type"), ({"body": b"Hello, World?"}, "body"),
                ({"missing": 200}, "/missing"), ({"encoding": True}, "encoded"), ({"close": False}, "connection")):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, message):
                self.check(**changes)


if __name__ == "__main__":
    unittest.main()

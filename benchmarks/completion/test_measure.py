import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import measure


def rows(repetitions, extra=0.0, skew=0.0):
    made = []
    for repetition, name, route, copy in measure.schedule(repetitions):
        value = 10.0 + repetition + (extra if route != measure.CELLS[name][1][0] else 0) + skew * copy
        made.append({"repetition": repetition, "cell": name, "route": route, "copy": copy, "refused": [], "late": False,
                     "metrics": dict.fromkeys(measure.METRICS, value)})
    return made


class MeasureTest(unittest.TestCase):
    def test_schedule_is_complete_and_balanced(self):
        order = list(measure.schedule(8))
        self.assertEqual(len(order), len(set(order)))
        self.assertEqual(len(order), 8 * measure.COPIES * sum(len(routes) for _, routes in measure.CELLS.values()))

    def test_roles_follow_the_order_of_creation(self):
        self.assertEqual([measure.role_of(i, True) for i in range(4)], ["main", "coordinator", "control", "workers"])
        self.assertEqual([measure.role_of(i, False) for i in range(3)], ["main", "control", "workers"])

    def test_a_known_difference_is_found_and_copies_agree(self):
        report = measure.compare(rows(4, extra=2.0), 4)["wait-20ms-1k"]
        self.assertAlmostEqual(report["differences"]["completion-owned against plain-timer"]["cpu_us"]["absolute"]["mean"], 2.0)
        self.assertTrue(report["copies_agree"])

    def test_copies_that_differ_do_not_agree(self):
        self.assertFalse(measure.compare(rows(4, skew=2.0), 4)["wait-20ms-1k"]["copies_agree"])

    def test_late_sends_refuse_only_the_latency(self):
        made = rows(2)
        made[0]["late"] = True
        report = measure.compare(made, 2)[made[0]["cell"]]
        found = next(iter(report["differences"].values()))
        self.assertIn("cpu_us", found)
        self.assertNotIn("json_p99_ms", found)

    def test_one_refused_or_missing_sample_refuses_the_cell(self):
        made = rows(2)
        made[0]["refused"] = ["rate"]
        cell = made[0]["cell"]
        report = measure.compare(made, 2)
        self.assertTrue(report[cell]["refused"])
        self.assertFalse(report[cell]["differences"])
        self.assertTrue(measure.compare(made[1:], 2)[cell]["refused"])


if __name__ == "__main__":
    unittest.main()

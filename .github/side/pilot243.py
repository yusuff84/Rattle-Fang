"""The cells of repeat827.py that the rule for slow handlers can change, and some that it must not change. `both` is the version
before this rule, `seen` the one with it. Same arguments."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repeat827 as repeat

for part in ("one", "two"):
    repeat.SERVERS[part] = ("release", "both", "seen", "axum")
plain = repeat.servers


def servers(part, cell):
    """Axum only takes part in the calibration, so that the rates are those of the comparison."""
    return [arm for arm in plain(part, cell) if cell.group == "capacity" or not arm.startswith("axum")]


repeat.servers = servers
repeat.REPETITIONS = {50: 4, 65: 4, 80: 6}  # About half of those of the comparison. The cells with slow handlers keep all of theirs.
sys.exit(repeat.main())

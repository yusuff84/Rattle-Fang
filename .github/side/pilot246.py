"""The build with the repairs (`both`) against the one that the trials have measured (`before`), in the cells of repeat827.py that carry
the numbers of the report. Same arguments."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repeat827 as repeat

for part in ("one", "two"):
    repeat.SERVERS[part] = ("release", "before", "both", "axum")
plain = repeat.servers


def servers(part, cell):
    """Axum only takes part in the calibration, so that the rates are those of the comparison."""
    return [arm for arm in plain(part, cell) if cell.group == "capacity" or not arm.startswith("axum")]


repeat.servers = servers
repeat.REPETITIONS = {50: 4, 65: 4, 80: 6}  # About half of those of the comparison.
repeat.SLOW_REPETITIONS = 8
sys.exit(repeat.main())

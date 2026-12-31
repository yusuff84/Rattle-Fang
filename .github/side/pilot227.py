"""A pilot of repeat827.py that also measures the steps before the last change of their rules, under the name `before`. Same arguments."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import repeat827 as repeat

for part in ("two", "three"):
    repeat.SERVERS[part] = ("release", "before", "both", "axum")
repeat.REPETITIONS, repeat.SLOW_REPETITIONS = {50: 4, 65: 4, 80: 6}, 4  # About half of those of the comparison.
sys.exit(repeat.main())

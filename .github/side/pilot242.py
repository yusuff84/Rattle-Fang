"""The hard cases of repeat827.py with two versions of both steps: `both` lets each worker wait for one report, `wide` lets one that waits alone
take all of them. Same arguments."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import repeat827 as repeat

for part in ("two", "three"):
    repeat.SERVERS[part] = ("release", "both", "wide", "axum")
repeat.REPETITIONS, repeat.SLOW_REPETITIONS = {50: 4, 65: 4, 80: 6}, 4  # About half of those of the comparison.
sys.exit(repeat.main())

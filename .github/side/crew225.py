"""Which rule keeps two server CPUs busy at high load? Server and client on different cores, two CPUs each, up to 64 requests per connection.
Arguments: those of repeat827.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repeat827 as repeat

NAMES = ("release", "both", "crew", "mid", "early", "calm", "pair", "axum")


def cells(part):
    found = [repeat.Cell("reused", clients, share, repeat.KEEP, False, None) for clients in (16, 64, 256, 1024) for share in (50, 65, 80)]
    return found + [repeat.Cell("reused", 64, share, repeat.KEEP, True, None) for share in (50, 65, 80)]


repeat.SERVERS, repeat.cells, repeat.servers = {"two": NAMES}, cells, lambda part, cell: list(NAMES)
repeat.CALIBRATIONS, repeat.REPETITIONS = 3, {50: 5, 65: 5, 80: 6}
if __name__ == "__main__":
    sys.exit(repeat.main())

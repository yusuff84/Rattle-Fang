"""From which load on should a second worker wait for reports? Server and client on different cores, two CPUs each, up to 64 requests per connection.
Arguments: those of repeat827.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repeat827 as repeat

NAMES = ("release", "both", "crew", "late", "later")
SHARES = (50, 65, 72, 80)


def cells(part):
    found = [repeat.Cell("reused", clients, share, repeat.KEEP, False, None) for clients in (16, 64, 256, 1024) for share in SHARES]
    return found + [repeat.Cell("reused", clients, share, repeat.KEEP, True, None) for clients in (64, 1024) for share in SHARES[1:]]


def servers(part, cell):
    return list(repeat.CALIBRATED) if cell.group == "capacity" else ["release-copy", *NAMES]


repeat.SERVERS, repeat.cells, repeat.servers = {"two": (*NAMES, "axum")}, cells, servers
repeat.CALIBRATIONS, repeat.REPETITIONS = 3, dict.fromkeys(SHARES, 5)
if __name__ == "__main__":
    sys.exit(repeat.main())

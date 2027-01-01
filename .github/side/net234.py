"""Which limits suit the workers that wait for reports, and does it help if the only one that waits takes all reports with one call?
Server and client on different cores, two CPUs each, up to 64 requests per connection. Arguments: those of repeat827.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repeat827 as repeat

# One binary reads these limits when its pool starts: another worker goes on if each is busy for more than so many percent, one stops if each
# is busy for less than so many, a busy worker calls a resting one if it leaves so many reports to others, whether a worker takes all reports
# while nobody else waits, after how many reports in a row it looks for many without waiting, and the microseconds between two choices.
NEVER = 4_000_000_000
LIMITS = {
    "crew": (85, 35, 4, 0, 8, 10_000),
    "net": (85, 35, 4, 1, 8, 10_000),
    "netonly": (85, 35, 4, 1, NEVER, 10_000),
    "latenet": (100, 45, 4, 1, 8, 10_000),
    "altnet": (100, 60, 4, 1, 8, 2_000),
    "one": (1_000, 0, 4, 0, 8, 10_000),
    "onenet": (1_000, 0, 4, 1, 8, 10_000),
    "onenet2": (1_000, 0, 2, 1, 8, 10_000),
}
SHARES = {50: 6, 65: 8, 80: 10}
plain_take = repeat.take


def take(arm, *rest):
    Path("/tmp/fang-pace").write_text(" ".join(map(str, LIMITS.get(arm.removesuffix("-copy"), LIMITS["crew"]))))
    return plain_take(arm, *rest)


def cells(part):
    found = [repeat.Cell("reused", clients, share, repeat.KEEP, False, None) for clients in (16, 64, 256, 1024) for share in SHARES]
    return found + [repeat.Cell("reused", 64, share, repeat.KEEP, True, None) for share in SHARES]


def servers(part, cell):
    return list(repeat.CALIBRATED) if cell.group == "capacity" else ["release", "release-copy", *LIMITS]


repeat.SERVERS, repeat.cells, repeat.servers, repeat.take = {"two": ("release", *LIMITS, "axum")}, cells, servers, take
repeat.CALIBRATIONS, repeat.REPETITIONS = 3, SHARES
if __name__ == "__main__":
    sys.exit(repeat.main())

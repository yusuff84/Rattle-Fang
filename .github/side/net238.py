"""Which version of both steps of #827 suits two and three server CPUs, and why does a second busy worker cost CPU time?

two: the server has the two hardware threads of one core, and the client those of the other core.
cores: the server has one hardware thread of each core, and the client the others. A client that never sleeps then keeps both neighbors of the
server busy, so each worker always runs at the same speed, no matter whether the other one works at the same time.
three: the server has three CPUs, and the client the last one. Arguments: those of repeat827.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repeat827 as repeat

# Their number has to be even. A second copy shows how much two equal servers differ.
SERVERS = {
    "two": ("release", "release-copy", "later", "later-copy", "laternet", "laternet-copy"),
    "cores": ("release", "release-copy", "later", "later-copy", "laternet", "before"),
    "three": ("release", "release-copy", "later", "later2", "laternet", "before"),
}
REPETITIONS = {50: 6, 65: 8, 72: 8, 80: 10}
NUMBERS = {"two": 2, "cores": 2, "three": 3}


def reused(clients, share, polls): return repeat.Cell("reused", clients, share, repeat.KEEP, polls, None)


def cells(part):
    if part == "two":
        return [reused(clients, share, False) for clients in (16, 64, 256, 1024) for share in (50, 65, 72, 80)] + [reused(64, share, True) for share in (65, 72, 80)]
    if part == "cores":
        return [reused(clients, 80, True) for clients in (16, 64, 256, 1024)] + [reused(clients, 65, True) for clients in (64, 1024)] + [reused(clients, 80, False) for clients in (64, 1024)]
    # The client of this part has only one CPU, so the shares are those of what it can send.
    return [reused(clients, share, True) for clients in (16, 64, 256, 1024) for share in (50, 65, 80)] + [repeat.Cell("new", clients, 80, repeat.NEW, True, None) for clients in (64, 1024)]


def servers(part, cell):
    return ["axum" if name == "release-copy" and cell.group == "capacity" else name for name in SERVERS[part]]


plain_placements = repeat.apart.placements


def placements(cpus):
    places = plain_placements(cpus)
    if "cores" in sys.argv:
        one, other = places[2]["server"], places[2]["client"]
        places[2] = {"server": sorted([one[0], other[0]]), "idle": [], "client": sorted([one[1], other[1]])}
    return places


repeat.SERVERS = {part: tuple(dict.fromkeys(name.removesuffix("-copy") for name in (*names, "axum"))) for part, names in SERVERS.items()}
repeat.cells, repeat.servers, repeat.NUMBERS, repeat.apart.placements = cells, servers, NUMBERS, placements
repeat.CALIBRATIONS, repeat.REPETITIONS = 3, REPETITIONS
if __name__ == "__main__":
    sys.exit(repeat.main())

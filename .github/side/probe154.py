"""Does the machine work, and how much do its numbers vary? Arguments: binaries, echo servers, repetitions."""
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import gap_common as g
from neighbor154 import neighbor

binaries, echoes, repetitions = sys.argv[1], sys.argv[2], int(sys.argv[3])
found = g.layouts()
for repetition in range(repetitions):
    for place, clients, batch, rate, is_near in (("one", 64, 64, 0, False), ("one", 64, 64, 10000, False), ("one", 64, 64, 8000, True), ("split", 256, 1, 0, False), ("split", 64, 64, 20000, False)):
        for name in g.balanced(["base", "due", "pace", "axum"], repetition):
            row = g.measure(f"{binaries}/client", f"{binaries}/{name}", found[place], clients, batch, rate, total=32768, watch=neighbor(found[place][0]) if is_near else None)
            row.pop("trace", None)
            print(json.dumps(dict(kind="fixed" if rate else "free", server=name, place=f"probe-{place}{'-near' if is_near else ''}", clients=clients, batch=batch, share=rate,
                                  rate=rate, repetition=repetition, **row)), flush=True)
row = g.measure(f"{binaries}/client", f"{echoes}/pace --spin-us=110 --spin-every=1", found["one"], 64, 64, 0, total=16384)
print(json.dumps(dict(kind="free", server="pace", place="probe-spin110", clients=64, batch=64, share=0, rate=0, repetition=0, **row)), flush=True)

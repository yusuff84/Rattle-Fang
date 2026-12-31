"""Recompute the values of the second run from the kept times of every request, and count its slow requests.
Arguments: folder with one folder per runner, file with the offered rate of each runner and cell. Prints one line of JSON per sample and per pooled cell."""
import gzip, json, multiprocessing, sys
from pathlib import Path
import numpy as np

CLIENTS = 64
WAITS = ("blocked_ns", "late_ns", "dial_ns", "wire_ns", "receive_ns", "rest_ns")


def read(path):
    """The columns are byte planes: first the lowest byte of all numbers, then the next one."""
    with gzip.open(path) as file:
        head = json.loads(file.readline())
        assert tuple(head["columns"]) == WAITS and head["clients"] == CLIENTS
        found = {}
        for name in head["columns"]:
            planes = np.frombuffer(file.read(8 * head["count"]), np.uint8).reshape(8, head["count"])
            found[name] = np.ascontiguousarray(planes.T).view("<i8").reshape(-1)
        assert not file.read(1)
    return found


def at(ordered, permille): return round(float(ordered[(len(ordered) * permille + 999) // 1000 - 1]) / 1000, 3)


def scheduled(times, rate):
    """Like benchmarks/apart.py: from the due time, for a client that sends and reads without any delay of its own."""
    per_client = len(times["wire_ns"]) // CLIENTS
    need = (times["dial_ns"] + times["wire_ns"]).reshape(CLIENTS, per_client)
    due = np.fromiter(((request * CLIENTS + client) * 1_000_000_000 // rate for client in range(CLIENTS) for request in range(per_client)), np.int64, CLIENTS * per_client).reshape(CLIENTS, per_client)
    done, result = np.zeros(CLIENTS, np.int64), np.empty_like(need)
    for request in range(per_client):
        done = np.maximum(due[:, request], done) + need[:, request]
        result[:, request] = done - due[:, request]
    return result.reshape(-1)


def one(job):
    """All repetitions of one cell with one server on one runner."""
    runner, cell, server, paths, rate = job
    rows, kept, whole, parts, total, first, last = [], [], [], [], [], [], []
    for path in paths:
        times = read(path)
        latency = sum(times[name] for name in WAITS)
        opened = times["dial_ns"].reshape(CLIENTS, -1) > 0  # The first request of a connection that the client opens during the measurement.
        closing = np.zeros_like(opened)
        closing[:, :-1] = opened[:, 1:]  # The last request of a connection before the client opens the next one.
        open_ones, first_ones, last_ones = (times["wire_ns"][mask.reshape(-1)] for mask in (~opened, opened, closing & ~opened))
        ordered, wire, all_ones, receive = np.sort(open_ones), np.sort(times["wire_ns"]), np.sort(latency), np.sort(times["receive_ns"])
        due = scheduled(times, rate)
        rows.append(dict(kind="raw", runner=runner, cell=cell, server=server, repetition=int(path.name.split("-")[1]), count=len(latency), least=int(min(times[name].min() for name in WAITS)),
                         kept_p50_us=at(ordered, 500), kept_p99_us=at(ordered, 990), server_p50_us=at(wire, 500), server_p95_us=at(wire, 950), server_p99_us=at(wire, 990),
                         **{"server_p99.9_us": at(wire, 999)}, latency_p50_us=at(all_ones, 500), latency_p95_us=at(all_ones, 950), latency_p99_us=at(all_ones, 990),
                         **{"latency_p99.9_us": at(all_ones, 999)}, receive_p99_us=at(receive, 990), scheduled_p99_us=at(np.sort(due), 990),
                         first_p50_us=at(np.sort(first_ones), 500), first_p99_us=at(np.sort(first_ones), 990), last_p99_us=at(np.sort(last_ones), 990)))
        kept.append(open_ones); whole.append(due); total.append(latency); first.append(first_ones); last.append(last_ones)
        slow = latency >= all_ones[(len(latency) * 990 + 999) // 1000 - 1]
        parts.append([float(times[name][slow].mean()) / 1000 for name in WAITS])
    kept, whole, total, first, last = (np.sort(np.concatenate(part)) for part in (kept, whole, total, first, last))
    pooled = dict(kind="pooled", runner=runner, cell=cell, server=server, repetitions=len(paths))
    for name, values in (("kept", kept), ("scheduled", whole), ("latency", total), ("first", first), ("last", last)):
        pooled[name] = dict(count=len(values), p50=at(values, 500), p99=at(values, 990), p999=at(values, 999), p9999=round(float(values[-(-len(values) * 9999 // 10000) - 1]) / 1000, 3),
                            over={limit: int((values > limit * 1000).sum()) for limit in (100, 200, 500, 1000, 5000)})
    pooled["slowest"] = {name: round(sum(part[number] for part in parts) / len(parts), 3) for number, name in enumerate(WAITS)}
    return rows, pooled


def main():
    folder, rates = Path(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text())
    jobs = {}
    for path in sorted(folder.glob("*/times/*.times.gz")):
        runner, (cell, repetition, server) = path.parts[-3].rsplit("-", 1)[1], path.name.removesuffix(".times.gz").split("-", 2)
        jobs.setdefault((runner, cell, server), []).append(path)
    print(json.dumps(dict(kind="files", runners=len({key[0] for key in jobs}), cells=len(jobs), files=sum(map(len, jobs.values())))), flush=True)
    with multiprocessing.Pool() as pool:
        for rows, pooled in pool.imap_unordered(one, [(*key, paths, rates[key[0]][key[1]]) for key, paths in jobs.items()]):
            for row in (*rows, pooled): print(json.dumps(row))
    print(json.dumps(dict(kind="end")), flush=True)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Compare two Fang builds on request bodies in the balanced order of gap.py."""
import subprocess, sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gap, run  # noqa: E402

HEAD = b"POST /plaintext HTTP/1.1\r\nHost: 127.0.0.1\r\n"


def chunked(size, chunk):
    body = b"".join(b"%x\r\n" % min(chunk, size - at) + b"x" * min(chunk, size - at) + b"\r\n" for at in range(0, size, chunk))
    return HEAD + b"Transfer-Encoding: chunked\r\n\r\n" + body + b"0\r\n\r\n"


# The last four do not take the new path.
SHAPES = {
    "chunked-16K-by-4K": chunked(16384, 4096), "chunked-64K-by-8K": chunked(65536, 8192), "chunked-64K-whole": chunked(65536, 65536),
    "chunked-512": chunked(512, 512), "chunked-64K-by-1K": chunked(65536, 1024),
    "fixed-64K": HEAD + b"Content-Length: 65536\r\n\r\n" + b"x" * 65536, "get": b"GET /plaintext HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n",
}
FILES = Path(tempfile.mkdtemp())


def answer(port, request):
    """One response with a length on a kept connection."""
    import re, socket
    with socket.create_connection(("127.0.0.1", port), timeout=20) as one:
        one.sendall(request)
        data = b""
        while True:
            head, mark, rest = data.partition(b"\r\n\r\n")
            if mark and len(rest) == int(re.search(rb"(?i)content-length: *(\d+)", head)[1]):
                return data
            part = one.recv(4096)
            if not part:
                raise RuntimeError(f"no response, only {data[:200]}")
            data += part


def load(client, port, workload, clients, per_client, batch):
    request, response = FILES / workload, FILES / f"{workload}.answer"
    if not request.exists():
        request.write_bytes(SHAPES[workload])
        response.write_bytes(answer(port, SHAPES[workload]))
        if not response.read_bytes().startswith((b"HTTP/1.1 200 ", b"HTTP/1.1 405 ")):
            raise RuntimeError(f"{workload} was refused: {response.read_bytes()}")
        print(workload, len(SHAPES[workload]), response.read_bytes(), flush=True)
    done = subprocess.run([client, str(port), str(clients), str(per_client), str(batch), str(request), str(response)],
                          capture_output=True, text=True, timeout=120)
    raw = gap.json.loads(done.stdout)
    if done.returncode or raw["errors"] or raw["connections"] != clients * gap.math.ceil(per_client / batch):
        raise RuntimeError(f"failed load: exit {done.returncode}, {raw['errors']}, {raw['connections']} connections")
    return raw


gap.load = load
gap.windows = lambda clients, mode: (4, max(16, 1024 // clients))
gap.MODES = ("keep-alive",)
run.WORKLOADS = tuple(SHAPES)
gap.main()

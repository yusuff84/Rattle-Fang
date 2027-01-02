#!/usr/bin/env python3
"""Check that a server fixture answers like the others before anyone measures it.

The required part fails the check. The observed part lists how the servers differ where the workload does not depend
on it, so that a comparison can name these differences.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

# Isolated mode leaves out this directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run


ENDPOINTS = {
    "/plaintext": ("text/plain; charset=utf-8", b"Hello, World!"),
    "/json": ("application/json", b'{"message":"Hello, World!"}'),
}
BACKLOG = 4096
REQUESTS_PER_CONNECTION = 16  # The keep-alive batch of the ordinary matrices.
TIMEOUT_SECONDS = (4.0, 8.0)  # The fixtures ask for five seconds. Some servers check only once per second.
SOCKET_TIMEOUT = 10


class Connection:
    def __init__(self, port):
        self.socket = socket.create_connection(("127.0.0.1", port), timeout=SOCKET_TIMEOUT)
        self.pending = b""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.socket.close()

    def send(self, path, *fields, method="GET"):
        head = [f"{method} {path} HTTP/1.1", "Host: 127.0.0.1", *fields]
        self.socket.sendall("\r\n".join(head).encode() + b"\r\n\r\n")

    def read(self):
        """Return the status line, the header fields in order, the body and the bytes of one response."""
        while b"\r\n\r\n" not in self.pending:
            self.receive()
        head, rest = self.pending.split(b"\r\n\r\n", 1)
        status, *lines = head.decode("ascii").split("\r\n")
        fields = [(name.lower(), value.strip()) for name, _, value in (line.partition(":") for line in lines)]
        lengths = [value for name, value in fields if name == "content-length"]
        if len(lengths) != 1 or not lengths[0].isdecimal():
            raise ValueError(f"expected one content length: {fields}")
        self.pending = rest
        while len(self.pending) < int(lengths[0]):
            self.receive()
        body, self.pending = self.pending[:int(lengths[0])], self.pending[int(lengths[0]):]
        return status, fields, body, head + b"\r\n\r\n" + body

    def receive(self):
        data = self.socket.recv(65536)
        if not data:
            raise ConnectionError("the server closed the connection inside a response")
        self.pending += data

    def closed(self):
        """Tell whether the server closes the connection without another byte."""
        try:
            return not self.pending and self.socket.recv(1) == b""
        except ConnectionResetError:
            return True


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_response(path, response, close):
    status, fields, body, _ = response
    names = [name for name, _ in fields]
    values = dict(fields)
    content_type, expected = ENDPOINTS[path]
    require(status.startswith("HTTP/1.1 200"), f"{path}: status line {status!r}")
    require(len(names) == len(set(names)), f"{path}: repeated header fields {names}")
    require(values.get("content-type") == content_type, f"{path}: content type {values.get('content-type')!r}")
    require(body == expected, f"{path}: body {body!r}")
    require(not {"content-encoding", "transfer-encoding"} & set(names), f"{path}: encoded response {names}")
    require((values.get("connection", "keep-alive").lower() == "close") == close,
            f"{path}: connection {values.get('connection')!r} for close={close}")


def check_endpoints(port):
    """Use the connection policy of the client: kept connections, with a close on the last request."""
    shown = {}
    for path in ENDPOINTS:
        with Connection(port) as connection:
            for request in range(1, REQUESTS_PER_CONNECTION + 1):
                close = request == REQUESTS_PER_CONNECTION
                connection.send(path, *(["Connection: close"] if close else []))
                response = connection.read()
                check_response(path, response, close)
                if request == 1:
                    shown[path] = response[-1].decode("ascii")
            require(connection.closed(), f"{path}: the connection stays open after its last response")
        with Connection(port) as connection:
            connection.send(path, "Accept-Encoding: gzip, br", "Connection: close")
            check_response(path, connection.read(), True)
    with Connection(port) as connection:
        connection.send("/missing")
        status = connection.read()[0]
        require(status.startswith("HTTP/1.1 404"), f"/missing: status line {status!r}")
    return shown


def descendants(pid):
    return [int(child) for task in Path(f"/proc/{pid}/task").iterdir() for child in (task / "children").read_text().split()]


def seconds_until_close(port, start):
    """Return the time until the server gives up on a connection, or None if it still waits after the limit."""
    with Connection(port) as connection:
        start(connection)
        began = time.monotonic()
        try:
            while connection.socket.recv(65536):  # Some servers send an error response first.
                pass
        except TimeoutError:
            return None
        except ConnectionResetError:
            pass
        return round(time.monotonic() - began, 2)


def idle_after_response(connection):
    connection.send("/plaintext")
    connection.read()


def partial_head(connection):
    connection.socket.sendall(b"GET /plaintext HTTP/1.1\r\nHost:")


def served_on_one_connection(port, limit=300):
    with Connection(port) as connection:
        for request in range(limit):
            connection.send("/plaintext")
            if dict(connection.read()[1]).get("connection", "").lower() == "close":
                return request + 1
    return f"{limit} or more"


def answer_to_long_head(port, size):
    with Connection(port) as connection:
        try:
            connection.send("/plaintext", "X-Padding: " + "a" * size)
            return connection.read()[0]
        except (ConnectionError, ValueError) as error:
            return f"no complete response: {error}"


def stop(server):
    began = time.monotonic()
    server.stdin.close()
    code = server.wait(timeout=run.SERVER_TIMEOUT)
    require(code == 0, f"the server stopped with {code}")
    return round(time.monotonic() - began, 2)


def check(binary, timeouts):
    report = {}
    with tempfile.TemporaryDirectory() as directory:
        for part in ("responses", "timeouts"):
            output = Path(directory) / f"{part}.log"
            with output.open("w") as stdout:
                server = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=stdout)
            try:
                port = run.await_port(server, output)
                if part == "responses":
                    report["responses"] = check_endpoints(port)
                    queue = run.read_queue(port)["send_q"]
                    cap = int(Path("/proc/sys/net/core/somaxconn").read_text())
                    require(queue == min(BACKLOG, cap), f"listen backlog {queue}, expected {min(BACKLOG, cap)}")
                    require(not descendants(server.pid), "the server started other processes")
                    report.update(
                        backlog=queue, responses_on_one_connection=served_on_one_connection(port),
                        answer_to_9000_byte_field=answer_to_long_head(port, 9000),
                        threads=len(list(Path(f"/proc/{server.pid}/task").iterdir())))
                else:
                    for name, start in (("idle", idle_after_response), ("partial_head", partial_head)):
                        seconds = seconds_until_close(port, start)
                        report[f"{name}_timeout_seconds"] = seconds
                        low, high = TIMEOUT_SECONDS
                        require(not timeouts or (seconds is not None and low <= seconds <= high),
                                f"{name} connection closed after {seconds} seconds")
                report[f"stop_after_{part}_seconds"] = stop(server)
            finally:
                if server.poll() is None:
                    server.kill()
                    server.wait()
    refused = subprocess.run([binary, "--unknown-option"], stdin=subprocess.DEVNULL, capture_output=True, timeout=run.SERVER_TIMEOUT)
    require(refused.returncode != 0 and b"READY" not in refused.stdout, "the server accepts an unknown option")
    return report


def summary(reports):
    names = list(reports)
    lines = ["## Server fixtures", "", "Every server passed the required checks. The rows show what differs.", "",
             "| Property | " + " | ".join(names) + " |", "| --- |" + " --- |" * len(names)]
    for key in next(iter(reports.values())):
        if key != "responses":
            lines.append(f"| {key.replace('_', ' ')} | " + " | ".join(str(reports[name][key]) for name in names) + " |")
    for path in ENDPOINTS:
        sizes = [len(reports[name]["responses"][path]) for name in names]
        lines.append(f"| `{path}` response bytes | " + " | ".join(map(str, sizes)) + " |")
    for name in names:
        lines += ["", f"{name}:", "", "```http", reports[name]["responses"]["/plaintext"].replace("\r\n", "\n"), "```"]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--without-timeouts", action="append", default=[], metavar="NAME",
                        help="a server whose fixture sets no timeouts")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("servers", nargs="+", metavar="NAME=EXECUTABLE")
    args = parser.parse_args()
    binaries = dict(server.split("=", 1) for server in args.servers)
    # The checks mostly wait for timeouts, so the servers do not need to take turns.
    with ThreadPoolExecutor(len(binaries)) as executor:
        pending = {name: executor.submit(check, str(Path(binary).resolve()), name not in args.without_timeouts)
                   for name, binary in binaries.items()}
    reports = {}
    for name, result in pending.items():
        try:
            reports[name] = result.result()
        except Exception as error:
            raise RuntimeError(f"{name} does not match the other fixtures") from error
    args.output.with_suffix(".json").write_text(json.dumps(reports, indent=2) + "\n")
    args.output.with_suffix(".md").write_text(summary(reports))


if __name__ == "__main__":
    main()

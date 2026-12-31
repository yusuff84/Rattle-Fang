#!/usr/bin/env python3
"""Run one owned Fang server under Callgrind with a low and a high request count, and keep the original profiles."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
import socket
import subprocess


def _sibling(name):
    # Isolated Python mode does not put the script directory on sys.path.
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().with_name(name + ".py"))
    if spec is None or spec.loader is None:
        raise RuntimeError(name + " unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


exercise = _sibling("exercise")
report = _sibling("callgrind_report")

# Valgrind copies the cache of the host by default, and hosted runners differ.
OPTIONS = ("--tool=callgrind", "--dump-instr=yes", "--cache-sim=yes", "--branch-sim=yes",
           "--I1=32768,8,64", "--D1=32768,8,64", "--LL=33554432,16,64")
LOW, HIGH, REPETITIONS = 500, 2500, 5
MAX_REQUESTS, MAX_REPETITIONS = 100_000, 10
# Fang fixtures close a connection after 100 requests.
PER_CONNECTION = 100
STARTUP_SECONDS, SOCKET_SECONDS, STOP_SECONDS = 60, 60, 120
MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES, MAX_HEAD_LINE = 1024 * 1024, 16 * 1024 * 1024, 65536


class Refused(Exception):
    """The emulated server did not do the work, so there is no count."""


def exchange(connection, stream, request):
    """Send one request and return the status and the body of its response."""
    connection.sendall(request)
    match = re.fullmatch(rb"HTTP/1\.1 ([0-9]{3}) [^\r\n]*\r\n", stream.readline(MAX_HEAD_LINE))
    if match is None:
        raise Refused("the server closed a connection or sent an invalid response")
    length = None
    while (line := stream.readline(MAX_HEAD_LINE)) != b"\r\n":
        name, separator, value = line.partition(b":")
        if not separator or not line.endswith(b"\r\n"):
            raise Refused("the server closed a connection or sent an invalid response")
        if name.lower() == b"content-length":
            length = int(value) if value.strip().isdigit() else None
    if length is None or length > MAX_RESPONSE_BYTES:
        raise Refused("the response has no supported Content-Length")
    body = stream.read(length)
    if len(body) != length:
        raise Refused("the server closed a connection or sent an invalid response")
    return int(match[1]), body


def drive(port, request, requests, status):
    """Send sequential requests on kept connections. Every response must equal the first one."""
    first = None
    for start in range(0, requests, PER_CONNECTION):
        with socket.create_connection(("127.0.0.1", port), timeout=SOCKET_SECONDS) as connection, \
                connection.makefile("rb") as stream:
            for _ in range(min(PER_CONNECTION, requests - start)):
                answer = exchange(connection, stream, request)
                first = first or answer
                if answer != first or answer[0] != status:
                    raise Refused("the server sent an unexpected status or body")
    return {"status": first[0], "body_bytes": len(first[1]), "body_sha256": hashlib.sha256(first[1]).hexdigest()}


def emulate(directory, request, requests, repetition, status):
    name = report.profile_name(requests, repetition)
    command = ["valgrind", *OPTIONS, f"--callgrind-out-file={name}", "./loader", "./server", "server"]
    process = None
    with (directory / report.log_name(name)).open("wb") as log:
        try:
            process = subprocess.Popen(command, cwd=directory, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
            response = drive(exercise.read_ready_port(process, STARTUP_SECONDS), request, requests, status)
            process.stdin.close()
            if process.wait(timeout=STOP_SECONDS) != 0:
                raise Refused("the emulated server failed")
        except subprocess.TimeoutExpired:
            raise Refused("the emulated server did not stop in time") from None
        except RuntimeError as error:
            raise Refused(f"the emulated server did not start: {error}") from None
        except OSError:
            raise Refused("the connection to the emulated server failed") from None
        finally:
            exercise.close_fixture(process)
    if not (directory / name).is_file():
        raise Refused("Callgrind wrote no profile")
    return response


def valgrind_version():
    try:
        text = subprocess.run(["valgrind", "--version"], capture_output=True, text=True, timeout=30, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        raise Refused("valgrind is not installed or does not run") from None
    if not re.fullmatch(r"valgrind-[0-9A-Za-z.+-]{1,40}", text):
        raise Refused("valgrind has an unsupported version")
    return text


def collect(directory, workload, request, status, low, high, repetitions):
    version = valgrind_version()
    runs = [(requests, repetition) for repetition in range(repetitions) for requests in (low, high)]
    # One server at a time: a busy machine slows the emulation, and then work that depends on time runs more often.
    responses = [emulate(directory, request, *run, status) for run in runs]
    if any(response != responses[0] for response in responses):
        raise Refused("the responses differ between the runs")
    profiles = [report.profile_name(*run) for run in runs]
    names = [*report.OBJECTS, "request", *profiles, *map(report.log_name, profiles)]
    return {"schema_version": report.SCHEMA, "status": "complete", "reason": None, "workload": workload,
            "low": low, "high": high, "repetitions": repetitions, "requests_per_connection": PER_CONNECTION,
            "response": responses[0], "valgrind": version, "options": list(OPTIONS),
            "sha256": {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in names}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", required=True, type=Path, help="owned static Fang server that announces READY PORT")
    parser.add_argument("--loader", required=True, type=Path, help="compiled tools/hot-path/loader.c")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--path", help="target of a GET request without a body")
    source.add_argument("--request", type=Path, help="file with one complete HTTP/1.1 request")
    parser.add_argument("--name", required=True, help="label of the workload in the reports")
    parser.add_argument("--status", type=int, default=200)
    parser.add_argument("--low", type=int, default=LOW)
    parser.add_argument("--high", type=int, default=HIGH)
    parser.add_argument("--repetitions", type=int, default=REPETITIONS)
    parser.add_argument("--output", required=True, type=Path, help="new collection directory")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", args.name):
        parser.error("the name has 1-40 lowercase letters, digits or hyphens")
    if not (1 <= args.low < args.high <= MAX_REQUESTS and 1 <= args.repetitions <= MAX_REPETITIONS):
        parser.error("request counts or repetitions are outside their limits")
    if args.path is not None:
        if not re.fullmatch(r"/[!-~]{0,2047}", args.path):
            parser.error("the path must be an origin-form target")
        request = f"GET {args.path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode()
    else:
        request = report.read_bounded(args.request, MAX_REQUEST_BYTES)
        if b"\r\n\r\n" not in request or request.startswith(b"HEAD "):
            parser.error("the request must have a complete head and a method other than HEAD")
    directory = args.output
    directory.mkdir(mode=0o700, parents=False, exist_ok=False)
    # The copies bind the reports to the exact images and give them names without a private path.
    for name, path in (("server", args.server), ("loader", args.loader)):
        shutil.copyfile(path, directory / name)
        (directory / name).chmod(0o700)
    (directory / "request").write_bytes(request)
    try:
        receipt = collect(directory, args.name, request, args.status, args.low, args.high, args.repetitions)
    except Refused as error:
        receipt = {"schema_version": report.SCHEMA, "status": "unavailable", "reason": str(error)}
    (directory / report.COLLECTION).write_text(json.dumps(receipt, indent=1) + "\n")
    if receipt["status"] != "complete":
        parser.exit(1, f"collection unavailable: {receipt['reason']}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

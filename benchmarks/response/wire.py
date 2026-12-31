"""Compare the raw responses of two servers byte for byte, and some of them with bytes written down here."""
import socket, subprocess, sys

ROUTES = ("plaintext", "json", "body1k", "body16k", "body64k", "dense", "none", "reset", "unmodified", "failure", "moved", "selected", "missing")


def requests():
    for route in ROUTES:
        for method in ("GET", "HEAD", "POST"):
            for version in ("1.0", "1.1"):
                for connection in ("", "Connection: close\r\n", "Connection: keep-alive\r\n"):
                    yield f"{method} /{route} HTTP/{version}\r\nHost: x\r\n{connection}\r\n".encode()
    # Several responses on one connection, a malformed head, an unsupported coding and an oversized body.
    yield b"GET /plaintext HTTP/1.1\r\nHost: x\r\n\r\nHEAD /body1k HTTP/1.1\r\nHost: x\r\n\r\nGET /dense HTTP/1.1\r\nHost: x\r\n\r\n"
    yield b"GET / HTTP/1.1\r\n\r\n"
    yield b"HEAD / HTTP/1.1\r\n\r\n"
    yield b"broken\r\n\r\n"
    yield b"POST /json HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: gzip\r\n\r\n"
    yield b"POST /json HTTP/1.1\r\nHost: x\r\nContent-Length: 99999999\r\n\r\n"


def exchange(port, wire):
    with socket.create_connection(("127.0.0.1", port), timeout=20) as connection:
        connection.sendall(wire)
        connection.shutdown(socket.SHUT_WR)
        received = b""
        while part := connection.recv(1 << 20):
            received += part
        return received


def serve(path):
    server = subprocess.Popen([path], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    port = int(server.stdout.readline().split()[1])
    try:
        return [exchange(port, wire) for wire in requests()]
    finally:
        server.stdin.close()
        assert server.wait(timeout=30) == 0


def head(line, length, fields=b"", connection=b""):
    return b"HTTP/1.1 " + line + b"\r\n" + connection + fields + (b"Content-Length: %d\r\n" % length if length is not None else b"") + b"\r\n"


text = b"Content-Type: text/plain; charset=utf-8\r\n"
dense = text + b"".join(b"X-Field-%02d: %s\r\n" % (i, b"v" * 96) for i in range(30))
known = {
    b"GET /plaintext HTTP/1.1\r\nHost: x\r\n\r\n": head(b"200 OK", 13, text) + b"Hello, World!",
    b"HEAD /plaintext HTTP/1.1\r\nHost: x\r\n\r\n": head(b"200 OK", None, text),
    b"HEAD /body64k HTTP/1.1\r\nHost: x\r\n\r\n": head(b"200 OK", None, text),
    b"HEAD /selected HTTP/1.1\r\nHost: x\r\n\r\n": head(b"200 OK", 65536, text),
    b"HEAD /dense HTTP/1.1\r\nHost: x\r\n\r\n": head(b"200 OK", None, dense),
    b"HEAD /reset HTTP/1.1\r\nHost: x\r\n\r\n": head(b"205 Reset Content", None, b'ETag: "a"\r\n'),
    b"HEAD /json HTTP/1.1\r\nHost: x\r\n\r\n": head(b"405 Method Not Allowed", None, b"Allow: GET\r\n"),
    b"GET /plaintext HTTP/1.0\r\nHost: x\r\nConnection: keep-alive\r\n\r\n":
        b"HTTP/1.0 200 OK\r\nConnection: keep-alive\r\n" + text + b"Content-Length: 13\r\n\r\nHello, World!",
    b"GET /body64k HTTP/1.1\r\nHost: x\r\n\r\n": head(b"200 OK", 65536, text) + b"x" * 65536,
    b"GET /dense HTTP/1.1\r\nHost: x\r\n\r\n": head(b"200 OK", 13, dense) + b"x" * 13,
    b"GET /none HTTP/1.1\r\nHost: x\r\n\r\n": head(b"204 No Content", None, b'ETag: "a"\r\n'),
    b"GET /reset HTTP/1.1\r\nHost: x\r\n\r\n": head(b"205 Reset Content", 0, b'ETag: "a"\r\n'),
    b"GET /unmodified HTTP/1.1\r\nHost: x\r\n\r\n": head(b"304 Not Modified", None, b'ETag: "a"\r\n'),
}
base, candidate = serve(sys.argv[1]), serve(sys.argv[2])
sent = list(requests())
different = [wire for wire, a, b in zip(sent, base, candidate) if a != b]
wrong = [wire for wire, b in zip(sent, candidate) if wire in known and known[wire] != b]
silent = [wire for wire, a in zip(sent, base) if not a]
print(f"{len(sent)} requests, {len(different)} different, {len(wrong)} of {len(known)} against known bytes wrong, {len(silent)} without an answer")
for wire, a, b in zip(sent, base, candidate):
    if wire in different + wrong + silent:
        print(wire, a[:400], b[:400])
sys.exit(bool(different or wrong))

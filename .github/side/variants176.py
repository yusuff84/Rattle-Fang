"""Write two variants of the request generator. Each has only one half of what -arrivals changes. Arguments: main.go, directory."""
import sys
from pathlib import Path

source, directory = Path(sys.argv[1]).read_text(), Path(sys.argv[2])


def replace(text, old, new):
    if text.count(old) != 1:
        raise SystemExit(f"{text.count(old)} matches for {old!r}")
    return text.replace(old, new)


start = source.index("func (conn *stampedConn) Read(")
end = source.index("\n}\n", start) + 3
# The kernel takes receive times, but nobody asks for them: the plain read of Go.
quiet = source[:start] + """func (conn *stampedConn) Read(p []byte) (int, error) {
	n, err := conn.Conn.Read(p)
	conn.received = conn.sentNS + 1
	return n, err
}
""" + source[end:]
# The other way to read, without receive times in the kernel.
raw = replace(source, "refused = syscall.SetsockoptInt(int(fd), syscall.SOL_SOCKET, syscall.SO_TIMESTAMPNS, 1)", "_ = fd")
raw = replace(raw, """	received, ok := receiveTime(conn.control[:size])
	if !ok {
		return 0, errNoReceiveTime
	}
	conn.received = received
""", """	_ = size
	conn.received = conn.sentNS + 1
""")
for name, text in (("quiet", quiet), ("raw", raw)):
    (directory / name).mkdir(parents=True)
    (directory / name / "main.go").write_text(text)

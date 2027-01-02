#!/usr/bin/env python3
"""Negative controls for the drain verdict of the HTTP/2 wire client. They need no Fang binary."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location("http2_wire", Path(__file__).resolve().with_name("http2_wire.py"))
wire = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wire)

BODY = b"x" * 32768
CASES = ("health", "padded_echo", "slow_stream", "invalid_length_isolated", "expect", "malformed_sequence",
         "continuation_flood", "reset_flood", "end_without_reset", "end_after_response", "end_is_bounded",
         "closing_slots_give_way", "timeout_isolation", "trailers", "cooperative_cancellation")


def read(*frames):
    client, server = socket.socketpair()
    with client, server:
        for args in frames:
            wire.send(server, *args)
        server.shutdown(socket.SHUT_WR)
        return wire.whole_body(client, 1, 32768)


def data(flags, size=8192):
    return wire.DATA, flags, 1, b"x" * size


class WholeBody(unittest.TestCase):
    def test_accepts_a_body_with_its_end(self):
        self.assertEqual(read(data(0), data(0), data(0), data(wire.END)), BODY)
        self.assertEqual(read(data(0), data(0), data(0), data(0), data(wire.END, 0)), BODY)

    def test_refuses_a_whole_body_without_its_end(self):
        with self.assertRaises(EOFError):
            read(data(0), data(0), data(0), data(0))

    def test_refuses_a_wrong_length_and_other_frames(self):
        for frames in ((data(wire.END),), (data(0), data(0), data(0), data(0), data(wire.END)),
                       (data(0), (wire.RST, 0, 1, bytes(4)))):
            with self.subTest(frames=len(frames)), self.assertRaises(AssertionError):
                read(*frames)


class DrainVerdict(unittest.TestCase):
    def run_main(self, exit_code, goaway):
        """Everything passes except what the arguments change. Returns the printed record and the error."""
        child = f"import sys; print('READY 1', flush=True); sys.stdin.read(1); sys.exit({exit_code})"
        popen = subprocess.Popen

        def drain(_, process):
            process.stdin.write(b"\n")
            process.stdin.flush()

        passing = {name: mock.Mock(__name__=name) for name in CASES}
        output, error = io.StringIO(), None
        with mock.patch.multiple(wire, connect=mock.MagicMock(), curl_probe=lambda _: "skipped", drain=drain,
                                 to_the_end=lambda _: None, codes=lambda _: goaway, **passing), \
                mock.patch.object(wire.subprocess, "Popen",
                                  lambda _, **pipes: popen([sys.executable, "-I", "-c", child], **pipes)), \
                contextlib.redirect_stdout(output):
            try:
                wire.main("fixture")
            except AssertionError as caught:
                error = caught
        return json.loads(output.getvalue().splitlines()[-1]), error

    def test_records_a_clean_drain(self):
        record, error = self.run_main(0, [0])
        self.assertIsNone(error)
        self.assertEqual(record["drain"], "passed")

    def test_a_wrong_exit_or_goaway_is_not_recorded_as_passed(self):
        for exit_code, goaway in ((1, [0]), (0, [1]), (0, [])):
            with self.subTest(exit_code=exit_code, goaway=goaway):
                record, error = self.run_main(exit_code, goaway)
                self.assertIsNotNone(error)
                self.assertNotIn("drain", record)
                self.assertEqual(record["health"], "passed")


if __name__ == "__main__":
    unittest.main()

# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
"""elf.eh_frame_pointers: the absolute words of an exception table get relocations (py tests/eh_frame_test.py)."""
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools", "emitter"))
import elf  # noqa: E402

BASE = 0x8000


def entry(body):
    body += b"\0" * (-(len(body) + 4) % 4)
    return struct.pack("<I", len(body)) + body


def cie(aug, data):
    return entry(struct.pack("<IB", 0, 1) + aug + b"\0" + b"\x01\x78\x10" + bytes([len(data)]) + data)


class Table(unittest.TestCase):
    def fde(self, body):
        """An FDE of the entry at self.cie."""
        self.t += entry(struct.pack("<I", len(self.t) + 4 - self.cie) + body)

    def test_absolute_pointers(self):
        self.t = bytearray(b"\x90" * 16)
        # x32: "zPLR", handler and exception data absolute (0x03), function starts by distance (0x1b)
        self.cie = len(self.t)
        self.t += cie(b"zPLR", b"\x03" + struct.pack("<I", 0x10A28) + b"\x03\x1b")
        handler = self.cie + 4 + 4 + 1 + 5 + 3 + 1 + 1
        self.assertEqual(struct.unpack_from("<I", self.t, handler)[0], 0x10A28)
        first = len(self.t)
        self.fde(struct.pack("<iI", -100, 40) + b"\x04" + struct.pack("<I", 0x9000))
        self.fde(struct.pack("<iI", -60, 20) + b"\x04" + struct.pack("<I", 0))       # a function without exception data
        # "zR": nothing absolute
        self.cie = len(self.t)
        self.t += cie(b"zR", b"\x1b")
        self.fde(struct.pack("<iI", -40, 20) + b"\0")
        self.t += b"\0\0\0\0" + b"\xff" * 8
        self.assertEqual(elf.eh_frame_pointers(bytes(self.t), BASE, BASE + 16),
                         [BASE + handler, BASE + first + 4 + 4 + 8 + 1])

    def test_absolute_function_starts(self):
        self.t = bytearray()
        self.cie = 0
        self.t += cie(b"zR", b"\x03")
        at = len(self.t)
        self.fde(struct.pack("<II", 0x8100, 20) + b"\0")
        self.t += b"\0\0\0\0"
        self.assertEqual(elf.eh_frame_pointers(bytes(self.t), BASE, BASE), [BASE + at + 8])

    def test_no_end(self):
        with self.assertRaises(ValueError):
            elf.eh_frame_pointers(cie(b"zR", b"\x1b"), BASE, BASE)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
"""romls: data that only looks like a ROM header is no ROM. The tool tries every 4 KiB of an image, compressed parts included; once one of them
matched by chance and gave one "file" without a name and with a size of 4 GB, and the 64-bit image built from it failed.

    python3 -I tests/romls_test.py"""
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
import romls                                            # noqa: E402

BASE = 0x80000000


def entry(size, lin, att, name):
    b = struct.pack("<IIBB", size, lin, att, len(name)) + name.encode("utf-16-le")
    return b + b"\0" * (-len(b) % 4)


def rom(entries, more=0x3000):
    """One ROM: header page, root list at 0x200, root directory at 0x300, a file's data at 0x1000."""
    d = bytearray(0x1000 + more)
    struct.pack_into("<I", d, 140, BASE)
    struct.pack_into("<I", d, 148, BASE + 0x200)
    struct.pack_into("<iII", d, 0x200, 1, 0, BASE + 0x300)
    body = b"".join(entries)
    struct.pack_into("<i", d, 0x300, len(body))
    d[0x304:0x304 + len(body)] = body
    d[0x1000:0x1005] = b"hello"
    return bytes(d)


GOOD = [entry(5, BASE + 0x1000, 1, "Hello World.txt"), entry(0, BASE + 0x1000, 1, "empty.dat"), entry(5, BASE + 0x1000, 1, "\u0395\u03bb.txt")]
fails = 0


def check(what, blob, want):
    global fails
    got = [f["path"] for f in romls.roms(blob)]
    if got != want:
        fails += 1
        print("FAIL %s: %a, expected %a" % (what, got, want))


names = sorted(["hello world.txt", "empty.dat", "\u03b5\u03bb.txt"])
check("a ROM", rom(GOOD), names)
check("an entry without a name", rom([entry(4126474240, BASE + 0x1000, 0, "")]), [])
check("a name of control characters", rom([entry(5, BASE + 0x1000, 0, "\x01\x7f\x02")]), [])
check("a name with a path separator", rom([entry(5, BASE + 0x1000, 0, "a/b")]), [])
check("a file larger than the image", rom([entry(4126474240, BASE + 0x1000, 1, "big.bin")]), [])
check("an entry that ends behind its directory", rom([entry(5, BASE + 0x1000, 1, "cut.txt")[:-8]]), [])
check("chance data in front of a real ROM", rom([entry(4126474240, BASE + 0x1000, 0, "")]) + rom(GOOD), names)
print("romls_test: %s" % ("%d FAILED" % fails if fails else "OK"))
sys.exit(1 if fails else 0)

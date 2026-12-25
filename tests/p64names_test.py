# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
#
# Checks that a 64-bit ROM's file list keeps the spelling of the 32-bit release's: romls.py --names writes it, p64args.py --case takes it, and a
# program still finds its image by the lower-case name.
# Run: python3 pdk/tests/p64names_test.py
import os
import struct
import subprocess
import sys
import tempfile

TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools")
BASE = 0x80000000


def entry(size, lin, att, name):
    e = struct.pack("<IIBB", size, lin, att, len(name)) + name.encode("utf-16-le")
    return e + bytes(-len(e) % 4)


def rom(tree):
    """a ROM with only a header, a root list and directories: tree = {name: bytes | tree}"""
    b = bytearray(0x1000)

    def put(data):
        at = len(b)
        b.extend(data + bytes(-len(data) % 4))
        return BASE + at

    def directory(t):
        es = b"".join(entry(0, directory(v), 0x10, n) if isinstance(v, dict) else entry(len(v), put(v), 1, n) for n, v in t.items())
        return put(struct.pack("<i", len(es)) + es)

    root = directory(tree)
    struct.pack_into("<I", b, 140, BASE)
    struct.pack_into("<I", b, 148, put(struct.pack("<iII", 1, 0, root)))
    return bytes(b)


def main() -> int:
    with tempfile.TemporaryDirectory() as d:
        img, names, lst, out = (os.path.join(d, n) for n in ("rom.img", "names.args", "release.lst", "rom.args"))
        open(img, "wb").write(rom({"data": {"Sounds": {"Beep.wav": b"beep"}}, "Sys": {"Bin": {"Clock.EXE": b"x" * 200, "ENET.LDD": b"d" * 124}}}))
        r = subprocess.run([sys.executable, "-I", os.path.join(TOOLS, "romls.py"), img, "--extract", os.path.join(d, "x"), "--match", ".*",
                            "--names", names], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert "data/sounds/beep.wav\t4\n" in r.stdout, r.stdout
        open(lst, "w").write(r.stdout)
        dev = os.path.join(d, "devices.txt")
        r = subprocess.run([sys.executable, os.path.join(TOOLS, "p64args.py"), lst, os.path.join(d, "x"), out, "--case", names, "--nga",
                            "--devices", dev], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        a = open(out).read()
        assert "data\\Sounds\\Beep.wav=" in a, a
        assert "Sys\\Bin\\Clock.EXE=clock.exe" in a, a
        assert open(dev).read().split() == ["Sys\\Bin\\ENET.LDD"], open(dev).read()
    print("p64names_test: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())

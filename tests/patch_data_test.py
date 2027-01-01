# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
#
# Checks --patch-data of both ROM builders (tools/p64rom.py, tools/rombuild.py) on a synthetic image with two exported constants:
# the named one gets its value and nothing else changes; an ordinal the image does not export, an export outside the code section
# and a value that is not DLL@ORDINAL=VALUE stop the build. Run: python3 pdk/tests/patch_data_test.py
import importlib.util
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import p64rom  # noqa: E402

spec = importlib.util.spec_from_file_location("rombuild", os.path.join(HERE, "..", "tools", "rombuild.py"))
rb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rb)

BASE, HEAD = 0x8000, 0x80
CODE = struct.pack("<4I", 0x11111111, 0x22222222, 0x33333333, 0x44444444)
EXPORTS = (BASE + 4, BASE + 12, BASE + 0x1000)          # two constants, and one that lies in the data section


def image64():
    h = bytearray(HEAD)
    h[0x10:0x14] = b"PH64"
    struct.pack_into("<I", h, 0x30, len(CODE))
    struct.pack_into("<I", h, 0x4C, BASE)
    struct.pack_into("<II", h, 0x58, HEAD + len(CODE), len(EXPORTS))
    struct.pack_into("<I", h, 0x64, HEAD)
    return bytes(h) + CODE + struct.pack("<3Q", *EXPORTS)


def image32():
    i = rb.E32Xip.__new__(rb.E32Xip)
    i.zname, i.export_count, i.exports, i.link_code_base, i.code = "Sys\\Bin\\netups.dll", len(EXPORTS), list(EXPORTS), BASE, bytearray(CODE)
    return i


def stops(call):
    try:
        call()
    except SystemExit:
        return True
    return False


def main() -> int:
    want = struct.pack("<4I", 0x11111111, 0x22222222, 0x33333333, 0xFFFFFFFF)

    assert p64rom.parse_patches(["NetUps.dll@1=1", "netups.dll@2=0x10"]) == {"netups.dll": [(1, 1), (2, 16)]}
    for bad in ("netups.dll", "netups.dll@1", "netups.dll@x=1", "@1=1"):
        assert stops(lambda: p64rom.parse_patches([bad])), bad
    a = image64()
    b = p64rom.patch_data("netups.dll", a, [(2, -1)])
    assert b[HEAD:HEAD + len(CODE)] == want
    other = [i for i in range(len(a)) if a[i] != b[i] and not 0 <= i - HEAD < len(CODE)]
    assert other and all(0x14 <= i < 0x18 for i in other)         # the header checksum, nothing else
    for ordinal in (0, 3, 4):
        assert stops(lambda: p64rom.patch_data("netups.dll", a, [(ordinal, 1)])), ordinal

    i = image32()
    i.patch_data(2, -1)
    assert bytes(i.code) == want
    for ordinal in (0, 3, 4):
        assert stops(lambda: image32().patch_data(ordinal, 1)), ordinal
    print("patch_data_test: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())

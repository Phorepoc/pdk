# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""rom_syms_variant_test -- rom_syms.pick_variant: the variant of a library whose code and data make up the size in the ROM is taken.

    python3 tests/rom_syms_variant_test.py
"""
import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools", "ci"))
import rom_syms  # noqa: E402


def image(folder, name, code, data):
    h = bytearray(0x9C)
    h[16:20] = b"EPOC"
    struct.pack_into("<II", h, 0x30, code, data)
    with open(os.path.join(folder, name), "wb") as f:
        f.write(h)
    return os.path.join(folder, name + ".sym")


with tempfile.TemporaryDirectory() as d:
    sides = {n: image(d, n, c, s) for n, c, s in (("ws.dll", 5000, 100), ("ws_nga.dll", 9000, 40), ("ws_nga.exe", 7000, 0), ("alone.dll", 300, 0))}
    assert rom_syms.pick_variant("ws.dll", 5100, sides) == sides["ws.dll"]
    assert rom_syms.pick_variant("ws.dll", 9040, sides) == sides["ws_nga.dll"]
    assert rom_syms.pick_variant("ws.dll", 9020, sides) == sides["ws_nga.dll"], "aligned sections"
    assert rom_syms.pick_variant("ws.dll", 7000, sides) == sides["ws.dll"], "no variant fits: the plain name; a program is no variant of a library"
    assert rom_syms.pick_variant("alone.dll", 1, sides) == sides["alone.dll"], "no variants: the size does not matter"
    assert rom_syms.pick_variant("absent.dll", 1, sides) is None
print("rom_syms_variant_test: ok")

# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
#
# Checks the 64-bit image packer (tools/emitter/p64image.py) on a small x86-64 shared object made by the host
# compiler: every relocated word and every export survive a load at two run addresses above 4 GB (its self-check),
# and an import by name becomes an ordinal import. Skipped without a host gcc. Run: python3 pdk/tests/p64image_test.py
import os
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools", "emitter"))
import p64image as P64  # noqa: E402

SRC = r"""
#ifdef IMP
extern int imported(int);
char *before = (char *)&imported - 1;     /* an import with a negative addend */
#else
static int imported(int a) { return a; }
#endif
static int table[2] = { 1, 2 };
int *ptrs[2] = { &table[0], &table[1] };
int exported(int a) { return imported(a) + *ptrs[a & 1]; }
int entry(void) { return exported(0); }
"""


def main() -> int:
    gcc = shutil.which("gcc")
    if not gcc or sys.platform == "win32":
        print("p64image: skipped (no host gcc)")
        return 0
    with tempfile.TemporaryDirectory() as d:
        c = os.path.join(d, "t.c")
        with open(c, "w") as fh:
            fh.write(SRC)

        def link(out, *defs):
            r = subprocess.run([gcc, "-m64", "-O1", "-fno-pic", "-mcmodel=large", "-nostdlib", "-shared", *defs,
                                "-Wl,-z,noseparate-code", "-Wl,-z,norelro", "-Wl,-z,notext", "-Wl,--hash-style=sysv",
                                "-Wl,-e,entry", c, "-o", out], capture_output=True, text=True)
            return r.returncode == 0
        elf, elf_imp = os.path.join(d, "t.elf"), os.path.join(d, "ti.elf")
        if not (link(elf) and link(elf_imp, "-DIMP")):
            print("p64image: skipped (the host link failed)")
            return 0
        img = P64.build(elf, ["-", "exported"], "entry", False, uid3=0x1234, caps=0x8000, vid=0x5678)
        h = P64.parse(img)
        assert h["sig"] == P64.P64_SIGNATURE and h["flags"] & P64.FLAG_LP64 and h["exp_cnt"] == 2, h
        assert h["flags"] & (P64.FLAG_CPU[62] | P64.FLAG_CPU[183]) == P64.FLAG_CPU[62], h   # an x86-64 object, and only that
        assert struct.unpack_from("<4I", img, 0x80) == (0x1234, 0x5678, 0x8000, 0)      # secure id, vendor id, capabilities
        assert P64.selfcheck(elf, img, ["-", "exported"]) > 0
        # an import by name: an ordinal import of lib.dll (one DLL reference)
        img = P64.build(elf_imp, ["exported"], "entry", False, imports=[("lib.dll", ["-", "imported"])])
        assert b"lib.dll" in img
        assert b"\xff" * 8 in img            # its word holds the addend, the loader adds the address
        try:
            P64.build(elf_imp, [], "entry", False)
        except SystemExit as e:
            assert "imported" in str(e), e
        else:
            raise AssertionError("an import no list provides was accepted")
    print("p64image: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

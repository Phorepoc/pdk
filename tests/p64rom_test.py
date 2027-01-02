# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
#
# Checks the 64-bit ROM file list packer (tools/p64rom.py) on synthetic P64 headers: a complete set packs (the 64-bit
# image replaces the listed 32-bit one, the secondary is flagged, a duplicate entry is kept once), and every
# unresolved import (a missing DLL, an ordinal past the export count, an empty export entry) and every missing 64-bit image FAILS the pack
# with all problems named. Run: python3 pdk/tests/p64rom_test.py
import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import p64rom  # noqa: E402


def image(exe, exports, imports):
    """A P64 header with only the fields the packer reads: uid1, "PH64", import count/offset, export count."""
    h = bytearray(0x80)
    struct.pack_into("<I", h, 0, p64rom.UID1_EXE if exe else p64rom.UID1_DLL)
    h[0x10:0x14] = b"PH64"
    struct.pack_into("<I", h, 0x54, len(imports))
    struct.pack_into("<I", h, 0x5C, exports)
    struct.pack_into("<I", h, 0x64, len(h))
    struct.pack_into("<I", h, 0x6C, len(h))
    blk = bytearray(struct.pack("<I", len(imports)))
    for name, ords in imports:
        n = name.encode()
        blk += struct.pack("<I", len(n)) + n + b"\0" * ((-len(n)) % 4) + struct.pack("<I", len(ords))
        for k, o in enumerate(ords):
            blk += struct.pack("<II", 8 * k, o)
    return bytes(h + blk)


def setup(d, efile_imports, with_bafl=True):
    img = os.path.join(d, "img")
    os.makedirs(img)
    files = {"euser.dll": image(False, 10, []), "efile.exe": image(True, 0, efile_imports)}
    if with_bafl:
        files["bafl.dll"] = image(False, 3, [("euser.dll", [1, 10])])
    for n, b in files.items():
        open(os.path.join(img, n), "wb").write(b)
    data = os.path.join(d, "estart.txt")
    open(data, "w").write("C: 0 ELOCAL FAT 0 FS_FORMAT_CORRUPT\n")
    args = os.path.join(d, "args.txt")
    lines = ["--xip", r"sys\bin\euser.dll=/build/x32/euser_x32.dll", "--xip", r"sys\bin\bafl.dll=/build/x32/bafl.dll",
             "--xip", r"sys\bin\efile.exe=/build/x32/efile_x32.exe", "--data", r"sys\data\estart.txt=" + data,
             "--data", r"sys\data\estart.txt=" + data]
    open(args, "w").write("\n".join(lines) + "\n")
    return args, img


def fails(argv):
    try:
        p64rom.main(argv)
    except SystemExit as e:
        return "problem" in str(e)
    return False


def main() -> int:
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(os.path.join(d, "core", "registry"))
        with open(os.path.join(d, "core", "registry", "rom_heap.tsv"), "w") as f:
            f.write("# name heap-min heap-max stack\nefile.exe\t0x1000\t0x800000\t0x6000\nbig.exe\t0x1000\t0x800000\t0x90000\n")
        os.environ["PHOREPOC_CORE"] = os.path.join(d, "core")
        os.environ.pop("PHOREPOC_ADAPTATIONS", None)
        lim = p64rom.romlimits.exe_limits
        assert lim(r"sys\bin\EFILE.exe", 0, 0, 0) == (0x1000, 0x800000, 0x6000)
        assert lim(r"sys\bin\efile.exe", 0x2000, 0x900000, 0x14000, lp64=True) == (0x2000, 0x900000, 0x14000)
        assert lim(r"sys\bin\big.exe", 0, 0, 0, lp64=True)[2] == 0x100000
        assert lim(r"sys\bin\other.exe", 0, 0, 0, lp64=True) == (0x1000, 0x200000, 0x2000)
        args, img = setup(d, [("euser.dll", [2]), ("bafl.dll", [3])])
        out = os.path.join(d, "rom.bin")
        assert p64rom.main([args, out, "--images", img, "--builtin-device", r"sys\bin\esoundsc.ldd=ldd:3"]) == 0
        blob = open(out, "rb").read()
        assert blob[:4] == b"PORF"
        n = struct.unpack_from("<I", blob, 4)[0]
        ents = [struct.unpack_from("<96sIIII", blob, 8 + 112 * i) for i in range(n)]
        paths = [e[0].rstrip(b"\0").decode() for e in ents]
        assert paths == [r"sys\bin\euser.dll", r"sys\bin\bafl.dll", r"sys\bin\efile.exe", r"sys\data\estart.txt",
                         r"sys\bin\esoundsc.ldd"], paths
        assert [e[1] for e in ents] == [2, 2, 1, 0, 3] and [e[2] for e in ents] == [0, 0, 1, 0, 0]
        exe = ents[2]
        packed, own = blob[exe[3]:exe[3] + exe[4]], open(os.path.join(img, "efile.exe"), "rb").read()
        assert packed[:0x14] + packed[0x18:0x38] + packed[0x44:] == own[:0x14] + own[0x18:0x38] + own[0x44:]
        # the limits: the table's line, the stack doubled for 64-bit frames, with a header checksum that fits
        assert struct.unpack_from("<III", packed, 0x38) == (0x1000, 0x800000, 0xC000)
        chk = bytearray(packed)
        p64rom.e32image.set_header_crc(chk)
        assert bytes(chk) == packed
    with tempfile.TemporaryDirectory() as d:   # an ordinal past bafl's 3 exports
        args, img = setup(d, [("bafl.dll", [4])])
        assert fails([args, os.path.join(d, "rom.bin"), "--images", img])
        assert not os.path.exists(os.path.join(d, "rom.bin"))
    with tempfile.TemporaryDirectory() as d:   # a DLL that is not in the ROM
        args, img = setup(d, [("connmon.dll", [1])])
        assert fails([args, os.path.join(d, "rom.bin"), "--images", img])
    with tempfile.TemporaryDirectory() as d:   # a listed image with no 64-bit build
        args, img = setup(d, [("euser.dll", [1])], with_bafl=False)
        assert fails([args, os.path.join(d, "rom.bin"), "--images", img])
    # an import of an ordinal whose export entry is empty (an absent .def slot without the unimplemented stub)
    dll = bytearray(image(False, 2, []))
    struct.pack_into("<I", dll, 0x58, len(dll))
    dll += struct.pack("<QQ", 0x1000, 0)
    for ords, bad in (([1], False), ([1, 2], True)):
        errs = p64rom.unresolved([(r"sys\bin\x.dll", p64rom.KIND_DLL, 0, bytes(dll)),
                                  (r"sys\bin\a.exe", p64rom.KIND_EXE, 0, image(True, 0, [("x.dll", ords)]))])
        assert (errs == [r"sys\bin\a.exe imports ordinal(s) 2 of x.dll, whose export entry is empty"]) if bad else not errs, errs
    # the mark of the 32-bit payload: names and contents count, other files and the order do not
    f = lambda rom, data: (rom, p64rom.KIND_FILE, 0, data)
    a, b = f(r"sop64\bin32\a.dll", b"one"), f(r"sop64\bin32\b.dll", b"two")
    mark = p64rom.payload_mark([a, b, f(r"resource\x.rsc", b"1")])
    assert len(mark) == 32 and mark == p64rom.payload_mark([f(r"resource\x.rsc", b"2"), b, a])
    assert mark != p64rom.payload_mark([a, f(r"sop64\bin32\b.dll", b"twO")])
    assert mark != p64rom.payload_mark([a, f(r"sop64\bin32\c.dll", b"two")])
    assert p64rom.payload_mark([f(r"resource\x.rsc", b"1")]) is None
    print("p64rom_test: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())

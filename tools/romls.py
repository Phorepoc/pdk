#!/usr/bin/env python3
# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
"""romls -- list the files inside an EKA2 XIP ROM embedded anywhere in a blob (Phorepoc phorepoc.elf, a board's
update .img, a raw core image).  Finds the TRomHeader by scanning 4 KiB-aligned offsets for a consistent
iRomBase(@140)/iRomRootDirectoryList(@148) pair, then walks the TRomDir tree (format: pdk/tools/rombuild.py _dir_block).

    python3 -I tools/romls.py <blob> [--extract DIR --match REGEX] [--names FILE]

Prints `<path>\t<size>` per file (paths lower-cased, '/' separated).  --names writes the paths as the ROM spells them, in
the form p64args.py --case reads.  Library use: `roms(blob)` -> list of dicts {path, name (the ROM's spelling), size, off}
where `off` is the file's byte offset inside the blob (for reading .rsc/_reg.rsc/CenRep payloads).
"""
import re
import struct
import sys
import os


def _walk(d, base, rom_off, addr, prefix, out, depth=0):
    o = rom_off + (addr - base)
    if depth > 16 or o < 0 or o + 4 > len(d):
        raise ValueError
    size = struct.unpack_from("<i", d, o)[0]
    if size <= 0 or size > 0x400000:
        raise ValueError
    p, end = o + 4, o + 4 + size
    while p < end:
        fsz, lin, att, nl = struct.unpack_from("<IIBB", d, p)
        name = d[p + 10:p + 10 + 2 * nl].decode("utf-16-le", "replace")
        # chance data (a compressed part of the image) can look like a header: a real entry has a printable name, fits its directory and the image
        if not name or not name.replace(" ", "x").isprintable() or "\ufffd" in name or set(name) & set('\\/:*?"<>|') \
                or p + 10 + 2 * nl > end or (not att & 0x10 and fsz > len(d)):
            raise ValueError
        p = (p + 10 + 2 * nl + 3) & ~3
        path = prefix + name
        if att & 0x10:
            _walk(d, base, rom_off, lin, path + "/", out, depth + 1)
        else:
            out.append({"path": path.lower(), "name": path, "size": fsz, "off": rom_off + (lin - base)})


def roms(blob):
    d = blob if isinstance(blob, (bytes, bytearray)) else open(blob, "rb").read()
    best = {}
    cands = list(range(0, len(d) - 160, 0x1000))
    if d[1:4] == b"ELF" and d[4] == 2:                 # x86-64 phorepoc.elf: the ROM is a PT_LOAD segment
        po, = struct.unpack_from("<Q", d, 32)
        es, n = struct.unpack_from("<HH", d, 54)
        cands += [struct.unpack_from("<Q", d, po + i * es + 8)[0] for i in range(n)]
    for o in cands:
        if struct.unpack_from("<I", d, o)[0] == 0x43535250:   # 'PRSC' x86 XIP section (rombuild.build_xip_section)
            base, rdl = struct.unpack_from("<I", d, o + 8)[0], struct.unpack_from("<I", d, o + 20)[0]
        else:                                                # TRomHeader
            base, = struct.unpack_from("<I", d, o + 140)
            rdl, = struct.unpack_from("<I", d, o + 148)
        if base == 0 or base & 0xFFF or not (base < rdl < base + len(d) - o):
            continue
        r = o + (rdl - base)
        if r + 12 > len(d):
            continue
        n, _hw, root = struct.unpack_from("<iII", d, r)
        if not (1 <= n <= 4):
            continue
        out = []
        try:
            _walk(d, base, o, root, "", out)
        except (ValueError, struct.error):
            continue
        for f in out:                                    # union of every ROM found (core + XIP section)
            best.setdefault(f["path"], f)
    return sorted(best.values(), key=lambda f: f["path"])


def main():
    a = sys.argv[1:]
    files = roms(a[0])
    if "--extract" in a:
        dst = a[a.index("--extract") + 1]
        rx = re.compile(a[a.index("--match") + 1] if "--match" in a else ".")
        d = open(a[0], "rb").read()
        for f in files:
            if rx.search(f["path"]):
                p = os.path.join(dst, f["path"])
                os.makedirs(os.path.dirname(p), exist_ok=True)
                open(p, "wb").write(d[f["off"]:f["off"] + f["size"]])
    if "--names" in a:
        with open(a[a.index("--names") + 1], "w", encoding="utf-8", newline="\n") as o:
            for f in files:
                o.write("--data\n%s=\n" % f["name"].replace("/", "\\"))
    for f in files:
        print("%s\t%d" % (f["path"], f["size"]))


if __name__ == "__main__":
    main()

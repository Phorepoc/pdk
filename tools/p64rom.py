# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""p64rom -- the ROM file list of a 64-bit (LP64) image: the 32-bit ROM recipe's contents, packed for the 64-bit
kernels' ROM builder (kernel-lp64 os/kernel/lp64/p64rom.inc, which does rombuild's job at boot: XIP relocation,
import resolution, ROM headers, the directory tree).

Input = the same arch-neutral args file the 32-bit ROM is made from (`make_phorepoc_rom.sh ARGS_ONLY=1` prints its
path): `--xip Z=host[,...]`, `--data Z=host`, `--builtin-device Z=ldd:<id>|pdd:<id>`, one option and one value per
line. Only the images differ: each `--xip` names a 32-bit image, and the 64-bit image of the same leaf name is taken
from the `--images` directories (the 64-bit component build's output). Data files are used as listed.

The pack FAILS (exit 1, every problem listed) instead of leaving files out:
  * an `--xip` image with no 64-bit image in any `--images` directory;
  * an import the ROM cannot satisfy: a DLL that is not in the ROM, or an ordinal past the DLL's export count;
  * one ROM path listed with two different sources (the same file twice is kept once, as rombuild.py does);
  * a ROM path of 96 bytes or more.

Output format (PORF): "PORF", u32 count, count x {char path[96], u32 kind (0 file, 1 exe, 2 dll, 3 built-in
device), u32 flags (1 = the secondary process), u32 offset, u32 size}, then the file data, each 8-aligned. A
built-in device's data is its u32 id; the kernel's board hook supplies the factory.

    p64rom.py <args file> <out.bin> --images DIR [--images DIR ...] [--builtin-device Z=ldd:<id> ...]
              [--xip Z=<32-bit source> ...] [--omit <file>] [--secondary-name efile.exe] [--list out.txt]

An --xip image is the 64-bit image of its 32-bit source's leaf name, else of its ROM leaf name: a slot rename
(EWSRV.EXE = wserv.exe, ECONS.DLL = econswserv.dll, estart.exe = e32strt.exe) takes the image the 32-bit ROM took. --omit names images left out on purpose; each one is reported.
"""
import argparse
import hashlib
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "emitter")]
import e32image  # noqa: E402
import romlimits  # noqa: E402

UID1_EXE, UID1_DLL = 0x1000007A, 0x10000079
KIND_FILE, KIND_EXE, KIND_DLL, KIND_DEVICE = 0, 1, 2, 3
PATH_MAX = 96
PAYLOAD_MARK = r"private\e70157c2\payload.id"   # read by phesop64inst


def read_args(path):
    """(option, value) pairs of an args file: one option line, then its value line."""
    lines = [l.rstrip("\r\n") for l in open(path, encoding="utf-8")]
    out, i = [], 0
    while i < len(lines):
        opt = lines[i].strip()
        if not opt:
            i += 1
            continue
        if not opt.startswith("--"):
            raise SystemExit("p64rom: %s:%d: expected an option, got %r" % (path, i + 1, opt))
        if "=" in opt and opt.split("=", 1)[0] in ("--xip", "--data", "--builtin-device", "--patch-data"):
            o, v = opt.split("=", 1)
            out.append((o, v))
            i += 1
            continue
        if i + 1 >= len(lines):
            raise SystemExit("p64rom: %s: %s has no value" % (path, opt))
        out.append((opt, lines[i + 1].strip()))
        i += 2
    return out


def p64_info(data):
    """(exports, [(dll leaf, highest ordinal)]) of a P64 image, as the kernel's resolver reads them; None = not P64."""
    if len(data) < 0x80 or data[0x10:0x14] != b"PH64":
        return None
    refs, off = struct.unpack_from("<I", data, 0x54)[0], struct.unpack_from("<I", data, 0x6C)[0]
    exports = struct.unpack_from("<I", data, 0x5C)[0]
    imps, p = [], off + 4
    for _ in range(refs):
        nl = struct.unpack_from("<I", data, p)[0]
        name = data[p + 4:p + 4 + nl].decode("latin-1")
        p += 4 + ((nl + 3) & ~3)
        n = struct.unpack_from("<I", data, p)[0]
        p += 4
        ords = [struct.unpack_from("<I", data, p + 8 * k + 4)[0] for k in range(n)]
        p += 8 * n
        imps.append((name.lower(), max(ords) if ords else 0))
    return exports, imps


def with_limits(rom, data):
    """The EXE with the heap and stack limits of core/registry/rom_heap.tsv in its header, as rombuild.py gives them to a 32-bit one."""
    own = struct.unpack_from("<III", data, 0x38)     # heap min, heap max, stack
    new = romlimits.exe_limits(rom, *own, lp64=True)
    if new == own:
        return data
    data = bytearray(data)
    struct.pack_into("<III", data, 0x38, *new)
    e32image.set_header_crc(data)
    return bytes(data)


def parse_patches(values):
    """{dll leaf: [(ordinal, value)]} of the --patch-data values 'DLL@ORDINAL=VALUE' (rombuild.py's option as well)"""
    out = {}
    for v in values:
        name, _, rest = v.partition("@")
        ordinal, eq, value = rest.partition("=")
        if not (name and eq and ordinal.isdigit()):
            raise SystemExit("--patch-data %s: not DLL@ORDINAL=VALUE" % v)
        out.setdefault(name.lower(), []).append((int(ordinal), int(value, 0)))
    return out


def patch_data(rom, data, patches):
    """The image with other values for its exported constants (TInt / TUint32), as the release's `patchdata` lines set them."""
    data = bytearray(data)
    code_size = struct.unpack_from("<I", data, 0x30)[0]
    code_base = struct.unpack_from("<I", data, 0x4C)[0]
    at, n = struct.unpack_from("<II", data, 0x58)
    code_offset = struct.unpack_from("<I", data, 0x64)[0]
    for ordinal, value in patches:
        if not 1 <= ordinal <= n:
            raise SystemExit("--patch-data %s@%d: the image exports %d" % (rom, ordinal, n))
        off = struct.unpack_from("<Q", data, at + 8 * (ordinal - 1))[0] - code_base
        if not 0 <= off <= code_size - 4:
            raise SystemExit("--patch-data %s@%d: not a constant in the code section" % (rom, ordinal))
        struct.pack_into("<I", data, code_offset + off, value & 0xFFFFFFFF)
    e32image.set_header_crc(data)
    return bytes(data)


def leaf(zpath):
    return zpath.replace("/", "\\").split("\\")[-1].lower()


def collect(pairs, image_dirs, secondary, omit=frozenset(), omitted=None):
    """[(rom path, kind, flags, data)] in list order, or SystemExit with every problem."""
    index = {}
    for d in image_dirs:
        for f in sorted(os.listdir(d)):
            index.setdefault(f.lower(), os.path.join(d, f))
    errors, ents, seen = [], [], {}
    patches = parse_patches(v for o, v in pairs if o == "--patch-data")
    omitted = [] if omitted is None else omitted
    for opt, val in pairs:
        if opt not in ("--xip", "--data", "--builtin-device"):
            continue
        if "=" not in val:
            errors.append("%s %s: no '='" % (opt, val))
            continue
        rom, src = val.split("=", 1)
        src = src.split(",", 1)[0] if opt == "--xip" else src
        key = rom.replace("/", "\\").lower()
        if len(rom.encode()) >= PATH_MAX:
            errors.append("%s: ROM path of %d bytes (the limit is %d)" % (rom, len(rom.encode()), PATH_MAX - 1))
            continue
        if opt == "--builtin-device":
            kind_s, _, num = src.partition(":")
            if kind_s not in ("ldd", "pdd") or not num.isdigit():
                errors.append("%s: built-in device %r is not ldd:<id> or pdd:<id>" % (rom, src))
                continue
            host, data, kind = "@" + src, struct.pack("<I", int(num)), KIND_DEVICE
        elif opt == "--xip":
            if leaf(rom) in omit:
                omitted.append(rom)
                continue
            # the image of the 32-bit source's leaf name, else of the ROM path's: a slot rename takes the source
            # (Sys\Bin\EWSRV.EXE = wserv.exe, the graphical window server, not the text one built as ewsrv.exe)
            host = index.get(leaf(src)) or index.get(leaf(rom))
            if host is None:
                errors.append("%s: no 64-bit image %s in %s" % (rom, leaf(rom), ", ".join(image_dirs)))
                continue
            data = open(host, "rb").read()
            if p64_info(data) is None:
                errors.append("%s: %s is not a P64 image" % (rom, host))
                continue
            uid1 = struct.unpack_from("<I", data, 0)[0]
            kind = KIND_EXE if uid1 == UID1_EXE else KIND_DLL
            if kind == KIND_EXE:
                data = with_limits(rom, data)
            if leaf(rom) in patches:
                data = patch_data(rom, data, patches.pop(leaf(rom)))
        else:
            host = src
            if not os.path.isfile(host):
                errors.append("%s: data file %s does not exist" % (rom, host))
                continue
            data, kind = open(host, "rb").read(), KIND_FILE
        if key in seen:
            # two lists may name the same file (the board's data list and SoP64's 32-bit one): fine when the bytes match
            if seen[key][0] != host and seen[key][1] != data:
                errors.append("%s: listed twice with two different sources (%s, %s)" % (rom, seen[key][0], host))
            continue
        seen[key] = (host, data)
        flags = 1 if kind == KIND_EXE and leaf(rom) == secondary.lower() else 0
        ents.append((rom, kind, flags, data))
    errors += ["--patch-data %s: no such image in the ROM" % d for d in patches]
    if not errors:
        errors = unresolved(ents)
    if errors:
        for e in errors:
            print("p64rom: " + e, file=sys.stderr)
        raise SystemExit("p64rom: %d problem(s), no ROM written" % len(errors))
    if not any(f for _, _, f, _ in ents):
        raise SystemExit("p64rom: no secondary process %s among the images" % secondary)
    return ents


def payload_mark(ents):
    """SHA-256 over the 32-bit payload (every file under sop64\\, names and contents), or None when the ROM has none. The program
    that installs the payload compares it with the one of its last run: all files of a ROM carry the same time."""
    files = sorted((rom.replace("/", "\\").lower(), data) for rom, kind, _, data in ents if kind == KIND_FILE)
    h, n = hashlib.sha256(), 0
    for rom, data in files:
        if rom.startswith("sop64\\"):
            h.update(struct.pack("<II", len(rom), len(data)) + rom.encode() + data)
            n += 1
    return h.digest() if n else None


def empty_exports(data):
    """The ordinals whose export entry is 0 (an absent .def slot with no stub): the kernel's resolver refuses an import
    of one (P64Import, EP64ErrImports) as it does a missing DLL."""
    at, n = struct.unpack_from("<II", data, 0x58)
    return {o + 1 for o in range(n) if at and not struct.unpack_from("<Q", data, at + 8 * o)[0]}


def imported_ordinals(data):
    """{dll leaf: set of ordinals} a P64 image imports."""
    refs, p = struct.unpack_from("<I", data, 0x54)[0], struct.unpack_from("<I", data, 0x6C)[0] + 4
    out = {}
    for _ in range(refs):
        nl = struct.unpack_from("<I", data, p)[0]
        name = data[p + 4:p + 4 + nl].decode("latin-1").lower()
        p += 4 + ((nl + 3) & ~3)
        n = struct.unpack_from("<I", data, p)[0]
        out.setdefault(name, set()).update(struct.unpack_from("<I", data, p + 4 + 8 * k + 4)[0] for k in range(n))
        p += 4 + 8 * n
    return out


def unresolved(ents):
    images = {leaf(rom): data for rom, kind, _, data in ents if kind in (KIND_EXE, KIND_DLL)}
    exports = {k: p64_info(d)[0] for k, d in images.items()}
    empty = {}
    errors = []
    for rom, kind, _, data in ents:
        if kind not in (KIND_EXE, KIND_DLL):
            continue
        for dll, top in p64_info(data)[1]:
            if dll not in exports:
                errors.append("%s imports %s, which is not in the ROM" % (rom, dll))
            elif top > exports[dll]:
                errors.append("%s imports ordinal %d of %s, which exports %d" % (rom, top, dll, exports[dll]))
        for dll, ords in imported_ordinals(data).items():
            if dll in images:
                if dll not in empty:
                    empty[dll] = empty_exports(images[dll])
                bad = sorted(ords & empty[dll])
                if bad:
                    errors.append("%s imports ordinal(s) %s of %s, whose export entry is empty"
                                  % (rom, ",".join(map(str, bad[:12])) + (",..." if len(bad) > 12 else ""), dll))
    return errors


def pack(ents):
    hdr_len = 8 + len(ents) * (PATH_MAX + 16)
    off = (hdr_len + 7) & ~7
    body = bytearray(struct.pack("<4sI", b"PORF", len(ents)))
    for rom, kind, flags, data in ents:
        body += struct.pack("<%dsIIII" % PATH_MAX, rom.encode(), kind, flags, off, len(data))
        off = (off + len(data) + 7) & ~7
    body += b"\0" * (((hdr_len + 7) & ~7) - len(body))
    for _, _, _, data in ents:
        body += data + b"\0" * ((-len(data)) % 8)
    return bytes(body)


def main(argv=None):
    ap = argparse.ArgumentParser(description="pack a 64-bit ROM file list (PORF) from the ROM recipe's args file")
    ap.add_argument("args_file")
    ap.add_argument("out")
    ap.add_argument("--images", action="append", required=True, help="a directory of 64-bit (P64) images")
    ap.add_argument("--builtin-device", action="append", default=[],
                    help="a device linked into the kernel, 'Z-path=ldd:<id>|pdd:<id>' (as rombuild.py's option)")
    ap.add_argument("--secondary-name", default="efile.exe")
    ap.add_argument("--list", help="also write the packed list (kind, size, ROM path) here")
    ap.add_argument("--xip", action="append", default=[],
                    help="an image beyond the args file, 'Z-path=32-bit source' (the recipe's own core images)")
    ap.add_argument("--omit", help="a file of image leaf names left out on purpose (# comments: the reason), "
                    "each one reported; anything else missing still fails")
    a = ap.parse_args(argv)
    pairs = read_args(a.args_file) + [("--xip", v) for v in a.xip] + [("--builtin-device", v) for v in a.builtin_device]
    omit = set()
    if a.omit:
        for l in open(a.omit, encoding="utf-8"):
            l = l.split("#", 1)[0].strip().lower()
            if l:
                omit.add(l)
    omitted = []
    ents = collect(pairs, a.images, a.secondary_name, frozenset(omit), omitted)
    for r in omitted:
        print("p64rom: omitted (%s): %s" % (a.omit, r))
    mark = payload_mark(ents)
    if mark:
        ents.append((PAYLOAD_MARK, KIND_FILE, 0, mark))
    blob = pack(ents)
    with open(a.out, "wb") as f:
        f.write(blob)
    names = ("file", "exe", "dll", "dev")
    lines = ["%-4s %9d %s%s" % (names[k], len(d), r, " (secondary)" if fl else "") for r, k, fl, d in ents]
    if a.list:
        with open(a.list, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(lines) + "\n")
    print("p64rom: %d entries (%d images, %d files, %d built-in devices), %d bytes -> %s" % (
        len(ents), sum(1 for e in ents if e[1] in (KIND_EXE, KIND_DLL)), sum(1 for e in ents if e[1] == KIND_FILE),
        sum(1 for e in ents if e[1] == KIND_DEVICE), len(blob), a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())

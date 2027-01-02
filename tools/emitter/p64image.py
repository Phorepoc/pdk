# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""p64image -- the 64-bit (LP64) Symbian image: the E32Image layout for the arm64 and x64 ports.

The header and blocks are e32image.py's; what the 64-bit image changes:
  * its own signature ("PH64"), so no 32-bit loader takes it for an E32Image; iCpuIdentifier = 0x2003 (the 64-bit
    image format; both 64-bit ports use it) and iFlags |= KImageLP64 (0x00008000, a bit free in f32image.h);
  * iFlags also names the processor (0x00010000 = x86-64, 0x00020000 = AArch64, bits free in f32image.h): the loader
    refuses an image that names the other one. An image with neither bit is from before them and is taken as it is;
  * relocations keep the 4 KB page block format, with two types: 0x4000 = 64-bit word + code delta, 0x5000 = 64-bit
    word + data delta. A 32-bit absolute relocation is refused: a pointer truncated to 32 bits;
  * the export directory sits inside the code section with 8-byte entries (link-time addresses), each relocated;
  * iCodeBase / iDataBase stay 32-bit link-time bases; the run-time delta is 64-bit;
  * imports: [u32 block count], then per DLL [u32 name length][name, 4-aligned][u32 n][n x (u32 site, u32 ordinal)];
    a site is a code offset (bit 31 set = a data offset), and the 64-bit word there holds the addend.
  * the exception descriptor (V header) points at four relocated words: .eh_frame_hdr start/end, code start/end.

Input: an AArch64 or x86-64 ET_DYN linked with `-shared -z noseparate-code` (one RX PT_LOAD at 0, one RW PT_LOAD).
ELF64 and AArch64 relocation numbers: "ELF for the Arm 64-bit Architecture (AAELF64)" 5.7; x86-64 relocations are
mapped onto the same set (the x86-64 psABI numbers).

    p64image.py build <elf> <out> [--exe] [--entry SYM] [--export SYM ...] [--export-file F] [--import DLL=F ...]
                                  [--uid2 N] [--uid3 N] [--heap MIN,MAX] [--stack N] [--caps N]
    p64image.py check <elf> <img> [--export SYM ...]      (loads the image at two run addresses above 4 GB and
                                                           compares every relocated word with the ELF)
"""
import argparse
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import e32image as e32  # noqa: E402

CPU_ARMV8A64 = 0x2003
FLAG_LP64 = 0x00008000
FLAG_CPU = {62: 0x00010000, 183: 0x00020000}   # by e_machine: x86-64, AArch64
RELOC_TEXT64 = 0x4000
RELOC_DATA64 = 0x5000
P64_SIGNATURE = 0x34364850   # "PH64" LE: its own signature, so no 32-bit loader takes it for an E32Image

# AAELF64 5.7: relocation numbers
R_AARCH64_NONE, R_AARCH64_ABS64, R_AARCH64_ABS32, R_AARCH64_ABS16 = 0, 257, 258, 259
R_AARCH64_PREL64, R_AARCH64_PREL32 = 260, 261
R_AARCH64_GLOB_DAT, R_AARCH64_JUMP_SLOT, R_AARCH64_RELATIVE = 1025, 1026, 1027


# x86-64 psABI relocation numbers -> the AArch64 ones this tool handles (same meaning): NONE, 64, GLOB_DAT, JUMP_SLOT,
# RELATIVE; R_X86_64_32 / 32S (10, 11) -> ABS32 = the truncated-pointer detector; PC32 (2) -> PREL32
X86_64_RELOCS = {0: R_AARCH64_NONE, 1: R_AARCH64_ABS64, 6: R_AARCH64_GLOB_DAT, 7: R_AARCH64_JUMP_SLOT, 8: R_AARCH64_RELATIVE,
                 10: R_AARCH64_ABS32, 11: R_AARCH64_ABS32, 2: R_AARCH64_PREL32}


class Elf64:
    def __init__(self, path):
        self.b = b = open(path, "rb").read()
        if b[:4] != b"\x7fELF" or b[4] != 2 or b[5] != 1:
            raise SystemExit("not a little-endian ELF64: " + path)
        (self.type, self.machine, _, self.entry, phoff, shoff, _, _, phentsize, phnum, shentsize, shnum,
         shstrndx) = struct.unpack_from("<HHIQQQIHHHHHH", b, 16)
        if self.machine not in (183, 62):
            raise SystemExit("not AArch64 / x86-64 (e_machine %d)" % self.machine)
        if self.type != 3:
            raise SystemExit("need ET_DYN (link with -shared)")
        self.ph = [struct.unpack_from("<IIQQQQQQ", b, phoff + i * phentsize) for i in range(phnum)]
        self.sh = [struct.unpack_from("<IIQQQQIIQQ", b, shoff + i * shentsize) for i in range(shnum)]
        strtab = self.sh[shstrndx]
        self.names = [self._str(strtab[4], s[0]) for s in self.sh]

    def _str(self, off, i):
        e = self.b.index(b"\0", off + i)
        return self.b[off + i:e].decode()

    def loads(self):
        return [p for p in self.ph if p[0] == 1]   # PT_LOAD

    def symbols(self):
        out = {}
        for i, s in enumerate(self.sh):
            if s[1] in (2, 11):  # SYMTAB / DYNSYM
                strsec = self.sh[s[6]]
                for k in range(s[5] // 24):
                    name, info, other, shndx, value, size = struct.unpack_from("<IBBHQQ", self.b, s[4] + 24 * k)
                    if name and shndx != 0:
                        out.setdefault(self._str(strsec[4], name), value)
        return out

    def undefined_dynsyms(self):
        out = []
        for s in self.sh:
            if s[1] == 11:
                strsec = self.sh[s[6]]
                for k in range(1, s[5] // 24):
                    name, info, other, shndx, value, size = struct.unpack_from("<IBBHQQ", self.b, s[4] + 24 * k)
                    if shndx == 0 and name:
                        out.append(self._str(strsec[4], name))
        return out

    def dynrelocs(self):
        """(offset, type, symindex, addend) from every SHT_RELA in an allocated section (.rela.dyn/.rela.plt)."""
        out = []
        for s in self.sh:
            if s[1] == 4 and (s[2] & 2):  # SHT_RELA, SHF_ALLOC
                for k in range(s[5] // 24):
                    off, info, add = struct.unpack_from("<QQq", self.b, s[4] + 24 * k)
                    typ = info & 0xFFFFFFFF
                    if self.machine == 62:   # x86-64: onto the AArch64 numbers above
                        typ = X86_64_RELOCS.get(typ, 0x10000 + typ)
                    out.append((off, typ, info >> 32, add, s[6]))
        return out

    def dynsym_value(self, symtab_idx, i):
        s = self.sh[symtab_idx]
        name, info, other, shndx, value, size = struct.unpack_from("<IBBHQQ", self.b, s[4] + 24 * i)
        return shndx, value, self._str(self.sh[s[6]][4], name)


def layout(elf):
    loads = elf.loads()
    # lp64_image.ld: a third, read-only load after the data holds the dynamic linking tables (read here from the
    # ELF, not part of the image)
    if len(loads) == 3 and loads[2][1] == 4 and loads[2][3] >= loads[1][3] + loads[1][6]:
        loads = loads[:2]
    if len(loads) != 2 or loads[0][3] != 0 or not (loads[0][1] & 1) or not (loads[1][1] & 2):
        raise SystemExit("need exactly [RX @0, RW] PT_LOADs (link -shared -z noseparate-code); got %r"
                         % [(hex(p[3]), p[1]) for p in loads])
    rx, rw = loads
    code = bytearray(elf.b[rx[2]:rx[2] + rx[5]])
    code += b"\0" * (rx[6] - rx[5])
    # A RW load that holds only the linker's .dynamic and reserved GOT words (no dynamic relocation into it) is no
    # image data: nothing reads it at run time (the import/export/relocation tables are the image's own). Counted,
    # a DLL without writable statics (a locale DLL) would "have static data", which the loader refuses.
    inside = [elf.names[i] for i, s in enumerate(elf.sh)
              if (s[2] & 2) and s[5] and rw[3] <= s[3] < rw[3] + rw[6]]
    if ".dynamic" in inside and set(inside) <= {".dynamic", ".got", ".got.plt"} \
            and not any(rw[3] <= r[0] < rw[3] + rw[6] for r in elf.dynrelocs()):
        return rx[3], code, rw[3], bytearray(), 0
    # The same load holding import slots (the AArch64 PLT's .got.plt, GLOB_DAT words) is no writable static either:
    # it joins the code section at its link offset (the PLT reaches it PC-relative) and its slots become code-section
    # import sites, filled like a classic IAT. A locale DLL must load with no data segment: the kernel refuses static
    # data for a code segment created without a client process (LoadLocale -5 on arm64).
    if ".dynamic" in inside and set(inside) <= {".dynamic", ".got", ".got.plt"} and rw[6] == rw[5]:
        code += b"\0" * (rw[3] - rx[3] - len(code))
        code += elf.b[rw[2]:rw[2] + rw[5]]
        return rx[3], code, rw[3] + rw[6], bytearray(), 0
    data = bytearray(elf.b[rw[2]:rw[2] + rw[5]])
    # the data image starts on a 64-byte boundary of the ELF: the loader puts it at a page-aligned base, and a RW
    # load starting at 8 mod 16 would move every 16-aligned object to 8 mod 16 (SSE aligned stores fault). The
    # pad lies in the RX/RW gap.
    pad = rw[3] & 63
    return rx[3], code, rw[3] - pad, bytearray(pad) + data, rw[6] - rw[5]


def read_def(path):
    """An LP64 export list: one symbol per line, ordinal = line number (1-based), '-' = an absent ordinal.
    Comments: '#'."""
    names = [l.split("#")[0].strip() for l in open(path)]
    return [n for n in names if n]


def build(elf_path, exports=(), entry_sym=None, exe=False, uid2=0, uid3=0, imports=(), heap=None, stack=None, caps=0, vid=0):
    """imports: [(dll name, [export names in ordinal order])]. Every dynamic relocation against an undefined
    symbol becomes an import site: the word holds the addend, the loader adds the export's run address."""
    elf = Elf64(elf_path)
    ordinal = {}
    for dll, names in imports:
        for i, n in enumerate(names):
            ordinal.setdefault(n, (dll, i + 1))
    und = [n for n in elf.undefined_dynsyms() if n and n not in ordinal]
    if und:
        raise SystemExit("P64Image: undefined symbols no import list provides: %s" % ", ".join(und[:8]))
    code_base, code, data_base, data, bss = layout(elf)
    code_end, data_end = code_base + len(code), data_base + len(data) + bss
    syms = elf.symbols()

    def seg_of(addr):
        if code_base <= addr < code_end:
            return "code"
        if data_base <= addr <= data_end:
            return "data"
        if code_end <= addr < data_base:
            # the inter-segment gap: GNU ld drops an EMPTY .init_array but still places lp64_image.ld's
            # __init_array_start/__init_array_end there (both equal; the entry code only compares them). Data-relative.
            return "data"
        raise SystemExit("relocated value 0x%x outside the image" % addr)

    code_r, data_r = {}, {}
    imp_sites = {}      # dll -> [(site, ordinal)]; site = offset in the code section, bit 31 set = data section
    for off, typ, si, add, symsec in elf.dynrelocs():
        symsh = 0
        if typ == R_AARCH64_NONE:
            continue
        if typ == R_AARCH64_RELATIVE:
            val = add
        elif typ in (R_AARCH64_ABS64, R_AARCH64_GLOB_DAT, R_AARCH64_JUMP_SLOT):
            shndx, sval, name = elf.dynsym_value(symsec, si)
            if shndx == 0:
                dll, ordn = ordinal[name]
                a = (add if typ == R_AARCH64_ABS64 else 0) & 0xFFFFFFFFFFFFFFFF   # "symbol - 1": the loader adds modulo 2^64
                if seg_of(off) == "code":
                    struct.pack_into("<Q", code, off - code_base, a)
                    site = off - code_base
                else:
                    struct.pack_into("<Q", data, off - data_base, a)
                    site = 0x80000000 | (off - data_base)
                imp_sites.setdefault(dll, []).append((site, ordn))
                continue
            val = sval + add
            symsh = shndx
        elif typ in (R_AARCH64_ABS32, R_AARCH64_ABS16, R_AARCH64_PREL32):
            raise SystemExit("P64Image: 32-bit absolute relocation %d at 0x%x: a pointer truncated to 32 bits "
                             "(the LP64 bug detector)" % (typ, off))
        else:
            raise SystemExit("P64Image: unsupported dynamic relocation %d at 0x%x" % (typ, off))
        rtype = RELOC_TEXT64 if seg_of(val) == "code" else RELOC_DATA64
        # one past the end of the code segment (a rodata-last image's end pointer)
        # reads as the gap's data by address alone: a named symbol in a read-only section is code-relative
        if val == code_end and 0 < symsh < len(elf.sh) and (elf.sh[symsh][2] & 2) and not (elf.sh[symsh][2] & 1):
            rtype = RELOC_TEXT64
        if seg_of(off) == "code":
            struct.pack_into("<Q", code, off - code_base, val)
            code_r[off - code_base] = rtype
        else:
            struct.pack_into("<Q", data, off - data_base, val)
            data_r[off - data_base] = rtype

    # export directory: 8-aligned, inside the code section, one 64-bit reloc per entry
    text_len = (len(code) + 7) & ~7
    code += b"\0" * (text_len - len(code))
    exp_vals = []
    for name in exports:
        if name == "-":         # an absent ordinal (frozen .def slot this build does not provide): the image's
            exp_vals.append(syms.get("__unimpl_export"))    # unimplemented-export stub (lp64link), else entry 0
            continue
        if name not in syms:
            raise SystemExit("export %s: no such symbol" % name)
        exp_vals.append(syms[name])
    # the export directory must not overlap the data segment's LINK position relative to the code: an XIP image
    # keeps its initial .data there (the PLT reaches .got.plt PC-relative), so pad the code section past it
    if data or bss:    # (the exception descriptor is appended at len(code) too)
        min_at = (data_base - code_base + len(data) + bss + 7) & ~7
        if len(code) < min_at:
            code += b"\0" * (min_at - len(code))
    exp_at = len(code)
    for i, v in enumerate(exp_vals):
        code += struct.pack("<Q", v or 0)
        if v is None:
            continue
        code_r[exp_at + 8 * i] = RELOC_TEXT64 if seg_of(v) == "code" else RELOC_DATA64

    # the exception descriptor (E32ImageHeaderV.iExceptionDescriptor = its code offset | 1): four 64-bit
    # words {.eh_frame_hdr, its end, code start, code end}, relocated like the export directory. The kernel returns
    # it per code segment (UserSvr::ExceptionDescriptor(pc), as ARM's EHABI images' .ARM.exidx descriptor) and pheeh's
    # _dl_find_object hands libgcc the .eh_frame_hdr -- so C++ unwinding crosses every image without registration
    xd = 0
    ehf = [p for p in elf.ph if p[0] == 0x6474E550]    # PT_GNU_EH_FRAME (the linker's --eh-frame-hdr)
    if ehf and ehf[0][5] and code_base <= ehf[0][3] < code_end:
        code += b"\0" * ((-len(code)) % 8)
        xd = len(code)
        code += struct.pack("<QQQQ", ehf[0][3], ehf[0][3] + ehf[0][5], code_base, 0)
        struct.pack_into("<Q", code, xd + 24, code_base + len(code))
        for i in range(4):
            code_r[xd + 8 * i] = RELOC_TEXT64
    entry = syms[entry_sym] - code_base if entry_sym else elf.entry - code_base

    hdr = e32.E32ImageHeader()
    hdr.cpu = CPU_ARMV8A64
    hdr.sig = P64_SIGNATURE
    hdr.uid1 = e32.UID1_EXE if exe else e32.UID1_DLL
    hdr.uid2, hdr.uid3 = uid2, uid3
    hdr.module_version = 0x000A0000
    # the mmp's EPOCHEAPSIZE / EPOCSTACKSIZE (else e32image's defaults: heap 4 KB..1 MB, stack 8 KB)
    if heap:
        hdr.heap_size_min, hdr.heap_size_max = heap
    if stack:
        hdr.stack_size = stack
    hdr.flags = (FLAG_LP64 | FLAG_CPU[elf.machine] | e32.FLAG_IMPFMT_ELF | e32.FLAG_HDRFMT_V | (0 if exe else e32.FLAG_DLL))
    code_offset = (124 + 4 + 28 + 7) & ~7
    code_padded = bytes(code) + b"\0" * ((-len(code)) % 8)
    cursor = code_offset + len(code_padded)
    import_offset = cursor
    # the import section: [u32 block count] then per DLL [u32 name length][name, 4-aligned]
    # [u32 n][n x (u32 site, u32 ordinal)]; site = code offset, bit 31 = data offset; the word there holds the addend
    import_section = struct.pack("<I", len(imp_sites))
    for dll in sorted(imp_sites):
        nm = dll.encode()
        import_section += struct.pack("<I", len(nm)) + nm + b"\0" * ((-len(nm)) % 4)
        import_section += struct.pack("<I", len(imp_sites[dll]))
        for site, ordn in imp_sites[dll]:
            import_section += struct.pack("<II", site, ordn)
    cursor += len(import_section)
    data_padded = bytes(data) + b"\0" * ((-len(data)) % 4)
    data_offset = cursor if data else 0
    cursor += len(data_padded) if data else 0
    crs = e32.build_reloc_section(code_r) if code_r else b""
    code_reloc_offset = cursor if crs else 0
    cursor += len(crs)
    drs = e32.build_reloc_section(data_r) if data_r else b""
    data_reloc_offset = cursor if drs else 0
    cursor += len(drs)

    hdr.code_base, hdr.data_base = code_base, data_base
    hdr.dll_ref_table_count = len(imp_sites)
    hdr.code_offset, hdr.code_size, hdr.text_size = code_offset, len(code_padded), text_len
    hdr.entry_point = entry
    hdr.import_offset = import_offset
    hdr.data_offset, hdr.data_size, hdr.bss_size = data_offset, len(data), bss
    hdr.code_reloc_offset, hdr.data_reloc_offset = code_reloc_offset, data_reloc_offset
    hdr.export_dir_offset = code_offset + exp_at if exports else 0
    hdr.export_dir_count = len(exports)

    body = bytearray(hdr.pack())
    body += struct.pack("<I", 0)
    # caps: the mmp's CAPABILITY (two words), as an ARM image carries it; the kernel's ROM builder runs a ROM EXE with it
    body += e32.VSection(secure_id=uid3, vendor_id=vid, cap1=caps & 0xFFFFFFFF, cap2=caps >> 32, exception_des=(xd | 1) if xd else 0).pack()
    body += b"\0" * (code_offset - len(body))
    body += code_padded + import_section + (data_padded if data else b"") + crs + drs
    struct.pack_into("<I", body, 124, len(body))
    e32.set_header_crc(body)
    return bytes(body)


# ---- the loader model + self-check (what the kernel / F32 loader does, in Python) ----
def parse(img):
    f = struct.unpack_from("<31I", img, 0)
    h = dict(uid1=f[0], sig=f[4], crc=f[5], flags=f[11], code_size=f[12], data_size=f[13], bss=f[17],
             entry=f[18], code_base=f[19], data_base=f[20], exp_off=f[22], exp_cnt=f[23], text_size=f[24],
             code_off=f[25], data_off=f[26], imp_off=f[27], crel=f[28], drel=f[29])
    h["cpu"] = struct.unpack_from("<H", img, 122)[0]
    return h


def read_relocs(img, off):
    out = []
    if not off:
        return out
    size, n = struct.unpack_from("<II", img, off)
    p, end = off + 8, off + 8 + size
    while p < end:
        base, bsz = struct.unpack_from("<II", img, p)
        for k in range((bsz - 8) // 2):
            ent = struct.unpack_from("<H", img, p + 8 + 2 * k)[0]
            if ent:
                out.append((base + (ent & 0xFFF), ent & 0xF000))
        p += bsz
    if len(out) != n:
        raise SystemExit("reloc count mismatch %d != %d" % (len(out), n))
    return out


def load(img, code_run, data_run):
    """Relocate like the v64 loader: 64-bit words, 64-bit deltas. Returns (code, data, header)."""
    h = parse(img)
    if h["sig"] != P64_SIGNATURE or h["cpu"] != CPU_ARMV8A64 or not (h["flags"] & FLAG_LP64):
        raise SystemExit("not a P64Image")
    chk = bytearray(img[:h["code_off"]])
    struct.pack_into("<I", chk, 0x14, e32.KIMAGE_CRC_INITIALISER)
    if e32.mem_crc32(bytes(chk)) != h["crc"]:
        raise SystemExit("header CRC mismatch")
    code = bytearray(img[h["code_off"]:h["code_off"] + h["code_size"]])
    data = bytearray(img[h["data_off"]:h["data_off"] + h["data_size"]]) + bytearray(h["bss"]) if h["data_off"] else bytearray(h["bss"])
    cd, dd = code_run - h["code_base"], data_run - h["data_base"]
    for buf, relocs in ((code, read_relocs(img, h["crel"])), (data, read_relocs(img, h["drel"]))):
        for off, t in relocs:
            if t not in (RELOC_TEXT64, RELOC_DATA64):
                raise SystemExit("v64 image carries a 32-bit relocation type 0x%x at 0x%x" % (t, off))
            v = struct.unpack_from("<Q", buf, off)[0]
            struct.pack_into("<Q", buf, off, (v + (cd if t == RELOC_TEXT64 else dd)) & (2 ** 64 - 1))
    return code, data, h


def selfcheck(elf_path, img, exports=()):
    """Round trip: load the image at two run addresses above 4 GB and compare every relocated word and
    every export against the ELF's own semantics; every other byte must equal the ELF's."""
    elf = Elf64(elf_path)
    code_base, ecode, data_base, edata, bss = layout(elf)
    syms = elf.symbols()
    nrel = 0
    for code_run, data_run in ((0x0000_7F12_3450_0000, 0x0000_7F99_0000_0000), (0x1_0000_0000, 0x2_4000_0000)):
        code, data, h = load(img, code_run, data_run)

        def run(v):
            return v - code_base + code_run if code_base <= v < code_base + len(ecode) else v - data_base + data_run
        sites = set()
        for off, typ, si, add, symsec in elf.dynrelocs():
            if typ == R_AARCH64_NONE:
                continue
            val = add if typ == R_AARCH64_RELATIVE else elf.dynsym_value(symsec, si)[1] + add
            if code_base <= off < code_base + len(ecode):
                buf, o = code, off - code_base
            else:
                buf, o = data, off - data_base
            got = struct.unpack_from("<Q", buf, o)[0]
            if got != run(val):
                raise SystemExit("reloc @0x%x: got 0x%x want 0x%x" % (off, got, run(val)))
            sites.add(off)
            nrel += 1
        for i in range(len(ecode)):
            if code[i] != ecode[i] and not any(s <= code_base + i < s + 8 for s in sites):
                raise SystemExit("code byte 0x%x differs outside a reloc" % i)
        for i, name in enumerate(exports):
            if name == "-":
                continue
            got = struct.unpack_from("<Q", code, h["exp_off"] - h["code_off"] + 8 * i)[0]
            if got != run(syms[name]):
                raise SystemExit("export %d (%s): 0x%x != 0x%x" % (i + 1, name, got, run(syms[name])))
    return nrel // 2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=("build", "check"))
    ap.add_argument("elf")
    ap.add_argument("img")
    ap.add_argument("--exe", action="store_true")
    ap.add_argument("--entry")
    ap.add_argument("--export", action="append", default=[])
    ap.add_argument("--uid2", type=lambda s: int(s, 0), default=0)
    ap.add_argument("--uid3", type=lambda s: int(s, 0), default=0)
    ap.add_argument("--heap", help="MIN,MAX (the mmp's EPOCHEAPSIZE)")
    ap.add_argument("--stack", type=lambda s: int(s, 0), default=None, help="the mmp's EPOCSTACKSIZE")
    ap.add_argument("--caps", type=lambda s: int(s, 0), default=0, help="the capability set as one number (bit = TCapability)")
    ap.add_argument("--export-file", help="export list (ordinal = line number)")
    ap.add_argument("--import", dest="imports", action="append", default=[], help="DLLNAME=export-list file")
    a = ap.parse_args()
    if a.cmd == "build":
        exports = a.export + (read_def(a.export_file) if a.export_file else [])
        imports = [(i.split("=", 1)[0], read_def(i.split("=", 1)[1])) for i in a.imports]
        heap = tuple(int(x, 0) for x in a.heap.split(",")) if a.heap else None
        img = build(a.elf, exports, a.entry, a.exe, uid2=a.uid2, uid3=a.uid3, imports=imports, heap=heap, stack=a.stack,
                    caps=a.caps)
        open(a.img, "wb").write(img)
        print("P64IMAGE BUILD %s: %d bytes" % (a.img, len(img)))
    else:
        img = open(a.img, "rb").read()
        n = selfcheck(a.elf, img, a.export)
        h = parse(img)
        print("P64IMAGE SELFCHECK PASS: cpu=0x%x flags=0x%08x code=%d data=%d bss=%d relocs=%d exports=%d"
              % (h["cpu"], h["flags"], h["code_size"], h["data_size"], h["bss"], n, h["exp_cnt"]))


if __name__ == "__main__":
    main()

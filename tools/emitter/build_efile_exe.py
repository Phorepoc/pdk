# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""build_efile_exe -- emit EFILE.EXE (the F32 file server) as an E32Image from the unmodified 2010 source.

The link surface is closed (489 imports, all with a from-source provider). This script compiles the EFILE TUs
(efile.mmp + efile.mmh, the userland exexp / MARM arm) and turns the objects into an EXE-with-imports E32Image
that resolves against our from-source DLLs BY ORDINAL at load time:

    euser.dll  (build_euser_device.py)  -- 435 euseru.def ordinals
               + TTrap::Trap/UnTrap at the spare ordinals past euser_selftest
    efsrv.dll  (build_efsrv_device.py)  -- 39 F32 value-class ordinals
    hal.dll    (halu.def ordinal 1)             -- HAL::Get

Statically linked (not imports): libgcc (__aeabi_* arithmetic), REAL
common/gcchelp.cpp (operator new/delete over User::Alloc), and the two tiny
seam TUs in toolchain/efile_exe/ (modern-GCC RunThread + crt shim).

Mechanism per import: an ARM import veneer
        <name>:  ldr pc, [pc, #-4]
                 .word <ordinal>            (placed by build_dll's import loop)
The E32 import section names each veneer's WORD offset; at load the loader
reads the ordinal from the word and overwrites it with the resolved export
address, so the veneer becomes a one-instruction jump to the real function.
(EFILE has ZERO data imports -- verified against all three .def files -- so
veneers cover the entire surface.)

Run:  python3 build_efile_exe.py [out.exe]      (default out: BUILD/arm/device/efile.exe)
"""
from __future__ import annotations

import concurrent.futures as cf
import os
import linkstubs as LS                          # noqa: E402  (HERE is already on sys.path)
import struct
import subprocess
import sys

import build_euser_dll as BE
import devlink
from e32image import build_dll
from elf import extract
from euser_def import parse_def
from refcheck import check_image, format_result

HERE = os.path.dirname(os.path.abspath(__file__))
from paths import PDK, OS_ROOT, SYMBIAN, BUILD  # noqa: E402
LD_SCRIPT = os.path.join(HERE, "efile.ld")

EFILE_DEF = os.path.join(devlink.FS, "eabi", "efileu.def")

# efile.mmh: TARGETTYPE exexp, UID2/3, EPOCSTACKSIZE, EPOCHEAPSIZE.
UID2, UID3 = 0x1000008C, 0x100039E3
STACK_SIZE, HEAP_MIN, HEAP_MAX = 0x6000, 0x1000, 0x800000

ENTRY_NAME = "_E32Startup"
STUB_NAME = BE.STUB_NAME
EE = os.path.join(OS_ROOT, "toolchain", "efile_exe")

# TUs compiled here on top of the fileserver objects:
#   uc_exe.cia         REAL exexp entry point (_E32Startup; loader writes the
#                      codeseg unique ID at entry+12)
#   dev_exe_startup    RunThread for modern GCC (see that file)
#   gcchelp.cpp        REAL operator new/delete over User::Alloc
#   crt_shim.cpp       __cxa_pure_virtual / __aeabi_atexit / sized delete
#   unimpl_export.cpp  the loud stub behind efileu.def ordinals not linked in
EXTRA_SOURCES = [
    os.path.join(BE.B, "euser", "epoc", "arm", "uc_exe.cia"),
    os.path.join(EE, "dev_exe_startup.cpp"),
    os.path.join(BE.B, "common", "gcchelp.cpp"),
    os.path.join(EE, "crt_shim.cpp"),
    os.path.join(BE.ED, "unimpl_export.cpp"),
]
# Our TUs that need the fileserver's private headers (the include set of _FS_TUS below), and the --wrap
# each one implements:
#   ldr_builtin_devices.cpp  LoadLogicalDevice of a driver built into ekern = KErrAlreadyExists, not KErrNotFound
FS_DIR = os.path.join(SYMBIAN, "symbian-2010", "oss.FCL.sf.os.kernelhwsrv", "userlibandfileserver", "fileserver")
FS_SOURCES = [os.path.join(EE, "ldr_builtin_devices.cpp"), os.path.join(EE, "ph_vfpvec.cpp")]
FS_FLAGS = ["-DSYMBIAN_ENABLE_64_BIT_FILE_SERVER_API", "-DSYMBIAN_DISTINCT_LOCALE_MODEL", "-fno-access-control",
            *[a for d in ("inc", "sfile", "sfsrv", "ftrace") for a in ("-iquote", os.path.join(FS_DIR, d))],
            *["-I" + os.path.join(FS_DIR, d) for d in ("sfsrv", "sfile", "inc", "ftrace", "sfat32")]]
WRAPS = ["_ZN8E32Image11LoadCodeSegERK7RLdrReq"]

# The fileserver proper, from sfile/efile.mmp + efile.mmh (userland exexp; MARM/device #else branch). Skipped by design:
#   sf_lwins.cpp     -- WINS emulator only
#   sf_notifier.cpp  -- gated on SYMBIAN_F32_ENHANCED_CHANGE_NOTIFICATION (not set for this variant)
#   byte_pair.cpp / sr_rom(WINS) -- the non-MARM #else arms
# Include/define notes:
#  (1) SEPARATE-ARG -iquote for the fileserver's own include dirs: EFILE does #include "common.h" (quote form) and
#      symcc's -I on the kernel tree (kernel/eka/common) would shadow it with the kernel's common.h -> e32panic.h
#      -> `enum TBasePanic`, which collides with sf_std.h's `enum TFsFault`. -iquote is searched before every -I.
#  (2) -DSYMBIAN_ENABLE_64_BIT_FILE_SERVER_API: a variant-wide macro the real build sets (KCurrentPosition64 ...).
#      -DSYMBIAN_ENABLE_FAT_DIRECTORY_OPT, variant-wide on S^3 too: the FAT drives' folder cache of 128 to 256 KB instead of 16 KB.
#  (3) -fno-access-control: sf_func.h declares TFsAddCompositeMount::AddFsToCompositeMountL private unless __GCC32__
#      is defined (we do not: it pulls __declspec spellings that break e32def.h), and sf_std.h befriends that private
#      member -> modern g++ rejects it. Relaxes only the compile-time check; no layout/codegen change.
#  (4) halservices/hal/inc on the path for <hal.h>; (5) sfat32/ for <filesystem_fat.h> (sf_debug.cpp).
_FS_TUS = (
    [("sfsrv", n) for n in ("cl_file", "cl_cli", "cl_dir")]
    + [("sfile", n) for n in (
        "sf_amh", "sf_dat", "sf_debug", "sf_dir", "sf_drv", "sf_file", "sf_fmt", "sf_ldr", "sf_main", "sf_nbs",
        "sf_ses", "sf_svr", "sf_sys", "sf_utl", "sf_mnt", "sf_raw", "sf_prel", "sf_disk", "sf_request", "sf_ops",
        "sf_notify", "sf_thread", "sf_local", "sf_obj", "sf_ext", "sf_hash", "sf_plugin", "sf_plugin_ops",
        "sf_plugin_man", "Sf_plugin_util", "sf_cache_man", "sf_cache_client", "sf_file_cache", "sf_memory_man",
        "sf_memory_client", "sf_plugin_shim", "sf_notifier_handlers", "sf_pool", "sf_lepoc", "sf_inflate",
        "sf_cache", "sf_decomp", "sf_pgcompr")]
    + [("srom", "sr_rom")])
_FS_EXTRA = ["-DSYMBIAN_ENABLE_64_BIT_FILE_SERVER_API", "-DSYMBIAN_DISTINCT_LOCALE_MODEL", "-DSYMBIAN_ENABLE_FAT_DIRECTORY_OPT", "-fno-access-control",
             *[a for d in ("inc", "sfile", "sfsrv", "ftrace") for a in ("-iquote", os.path.join(FS_DIR, d))],
             *["-I" + os.path.join(FS_DIR, d) for d in ("sfsrv", "sfile", "inc", "ftrace", "sfat32")],
             "-I" + os.path.join(devlink.SRC, "kernel", "eka", "include"),
             "-I" + os.path.join(devlink.SRC, "halservices", "hal", "inc")]


_ORD_LINE = "*dest++ = *(TUint32*)(code + *iol++);"
_ORD_FIX = ("*dest++ = *(TUint32*)(code + *iol++) & 0xffff;"
            "   // the ordinal only: the import word's high half is the addend (vtable/typeinfo +8 ...), not part of the ordinal")


# After relocation, mark the VFP short-vector blocks of a RAM-loaded image for the kernel's emulation (ph_vfpvec.cpp):
# ARMv8 AArch32 has no FPSCR.LEN vectors, ARM11-era game code relies on them.
_RELOC_LINE = "r = RelocateCode();"
_RELOC_FIX = ("r = RelocateCode();"
              "\n\tif (r == KErrNone && !iUseCodePaging) { extern void PhPatchVfpVectors(TUint32*, TInt); "
              "PhPatchVfpVectors((TUint32*)iCodeLoadAddress, iTextSize); }")


# The test that a ROM DLL has the wanted exports: ordinals count from 1, the 2010 line tests the export after the wanted
# one (and reads past the end for the last): an import whose neighbour is absent was refused with KErrNotSupported.
_ROMEXP_LINE = "if (xd[*p] == 0)"
_ROMEXP_FIX = "if (*p != 0 && xd[*p - 1] == 0)"


def _patched(src: str, workdir: str) -> str:
    """The 2010 loader range-checks an ELF import's WHOLE code word as its ordinal (svElfDerivedGetImportInfo copies it
    unmasked into iCurrentImportList, which CheckRequiredImports then compares with the exporter's export count): an image
    that imports a vtable or typeinfo with an addend (`vtable for X + 8`, in every GCC typeinfo object) is refused with
    KErrNotSupported when it is loaded from RAM -- the Qt SIS and the games that import it. Mask the list to the ordinal
    (relocation, line ~682, already does). Everything else compiles from the baseline file unchanged."""
    if os.path.basename(src).lower() != "sf_lepoc.cpp":
        return src
    text = open(src, encoding="latin-1", newline="").read()
    if _ORD_LINE not in text:
        sys.exit("efile: sf_lepoc.cpp: the import-list line to patch is not where it was")
    out = os.path.join(workdir, "sf_lepoc.cpp")
    if _RELOC_LINE not in text:
        sys.exit("efile: sf_lepoc.cpp: the RelocateCode line to patch is not where it was")
    if text.count(_ROMEXP_LINE) != 1:
        sys.exit("efile: sf_lepoc.cpp: the line that tests a ROM export is not where it was")
    with open(out, "w", encoding="latin-1", newline="") as fh:
        fh.write(text.replace(_ORD_LINE, _ORD_FIX, 1).replace(_RELOC_LINE, _RELOC_FIX, 1).replace(_ROMEXP_LINE, _ROMEXP_FIX, 1))
    return out


def _compile_efile(workdir: str) -> list[str]:
    """Compile the fileserver TUs (+ byte_pair.cia) to ARM objects in workdir; returns the object paths."""
    from mmp import nocase
    env = dict(os.environ, SYMCC_ARM="1")
    # a corrected copy in core's toolchain/efile_exe/ (sf_thread.cpp) takes the place of the 2010 file
    ours = {n: os.path.join(EE, n + ".cpp") for _, n in _FS_TUS}
    srcs = [ours[n] if os.path.exists(ours[n]) else os.path.join(FS_DIR, d, n + ".cpp") for d, n in _FS_TUS]
    srcs.append(os.path.join(BE.B, "kernel", "arm", "byte_pair.cia"))
    srcs = [nocase(s) or s for s in srcs]
    srcs = [_patched(s, workdir) for s in srcs]

    def one(src):
        obj = os.path.join(workdir, os.path.basename(src) + ".o")
        # byte_pair.cia is hand-written ARM naked-asm; symcc keys on .cia (-marm, __CIA__, gnu++03)
        r = subprocess.run(["bash", BE.SYMCC, src, "-O2", "-fno-function-sections", "-fno-data-sections",
                            *_FS_EXTRA, "-o", obj], env=env, cwd=PDK, capture_output=True, text=True)
        return obj, r
    objs = []
    with cf.ThreadPoolExecutor(int(os.environ.get("MMP_JOBS", "8"))) as ex:
        for src, (obj, r) in zip(srcs, ex.map(one, srcs)):
            if r.returncode:
                sys.exit(f"efile: {os.path.basename(src)} failed:\n" + "\n".join(
                    l for l in (r.stdout + r.stderr).splitlines() if "error" in l)[:2000])
            objs.append(obj)
    return objs


def _compile_extras(workdir: str) -> list[str]:
    env = dict(os.environ, SYMCC_ARM="1")
    objs = []
    for src in EXTRA_SOURCES:
        obj = os.path.join(workdir, "efileexe_" + os.path.basename(src) + ".o")
        subprocess.run(["bash", BE.SYMCC, src, "-O2", "-DSYMBIAN_DISTINCT_LOCALE_MODEL", "-o", obj],
                       check=True, env=env, cwd=PDK)
        objs.append(obj)
    for src in FS_SOURCES:
        obj = os.path.join(workdir, "efileexe_" + os.path.basename(src) + ".o")
        subprocess.run(["bash", BE.SYMCC, src, "-O2", *FS_FLAGS, "-o", obj], check=True, env=env, cwd=PDK)
        objs.append(obj)
    return objs


def _link(objs: list[str], roots: list[str], out_elf: str, workdir: str,
          ignore_unresolved: bool) -> None:
    """BE._link with the EXE linker script (entry + .init_array bracket)."""
    rsp = os.path.join(workdir, "efile_roots.rsp")
    with open(rsp, "w") as fh:
        fh.write("\n".join(f"-Wl,-u,{n}" for n in roots))
    args = [BE.GCC, "-nostdlib", "-Wl,-q", "-Wl,--gc-sections",
            "-Wl,--no-demangle", f"@{rsp}", f"-Wl,-T,{LD_SCRIPT}", *[f"-Wl,--wrap={w}" for w in WRAPS],
            "-march=armv5te", "-marm", *objs, BE._libgcc(), "-o", out_elf]
    if ignore_unresolved:
        args.insert(1, "-Wl,--unresolved-symbols=ignore-all")
    subprocess.run(args, check=True)


def main() -> int:
    out_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(BE.DEVICE_DIR, "efile.exe")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    workdir = BE.workdir("efile_exe")

    objs = sorted(_compile_efile(os.path.join(BE.workdir("efile_objs"))))
    objs += _compile_extras(workdir)

    efile_def = parse_def(EFILE_DEF)
    def_names = set(efile_def.by_ordinal.values())
    defined = BE._nm("--defined-only", *objs)
    exportable = sorted(def_names & defined)
    roots = exportable + [ENTRY_NAME, STUB_NAME]

    # Pass 1: enumerate what the rooted closure imports.
    elf1 = os.path.join(workdir, "efile.pass1.elf")
    _link(objs, roots, elf1, workdir, ignore_unresolved=True)
    undefined = sorted(BE._nm("--undefined-only", elf1) - {""})

    imports, unmapped = devlink.split_missing(undefined, own_dll="efile.exe")
    if unmapped:
        sys.exit("imports with NO ordinal provider (link surface regression?):\n  "
                 + "\n  ".join(unmapped))

    # Pass 2: clean link with the import veneers in place.
    veneer_obj = devlink.make_veneers(workdir, imports, "efile")
    elf2 = os.path.join(workdir, "efile.elf")
    _link(objs + [veneer_obj], roots, elf2, workdir, ignore_unresolved=False)
    with open(elf2, "rb") as fh:
        ext = extract(fh.read())

    for name in (ENTRY_NAME, STUB_NAME):
        if name not in ext.symbols:
            sys.exit(f"required symbol {name!r} not in ELF")

    # Import blocks: the veneer's WORD (entry+4) offset, grouped per DLL.
    import_list = devlink.import_blocks(ext, imports)

    # Export table (efileu.def): real where linked, else the loud unimpl stub.
    stub_off = ext.symbols[STUB_NAME] - ext.code_base
    export_offsets, real = [], 0
    exportable_set = set(exportable)
    for ordn in range(1, efile_def.max_ordinal + 1):
        name = efile_def.name(ordn)
        if name in exportable_set and name in ext.symbols:
            export_offsets.append(ext.symbols[name] - ext.code_base)
            real += 1
        else:
            export_offsets.append(stub_off)

    n_imp = sum(len(e) for _, e in import_list)
    print("EFILE.EXE (from-source F32 file server, EXE-with-imports E32Image)")
    print(f"code: {len(ext.code)} B @0x{ext.code_base:X}   "
          f"data: {len(ext.data)} B   bss: {ext.bss_size} B")
    print(f"entry: {ENTRY_NAME} @ code+0x{ext.symbols[ENTRY_NAME] - ext.code_base:X}")
    print(f"imports: {n_imp} across {len(import_list)} DLLs  ("
          + ", ".join(f"{dll} {len(e)}" for dll, e in import_list) + ")")
    print(f"exports: {len(export_offsets)} ordinals ({real} real, "
          f"{efile_def.max_ordinal - real} -> unimpl stub)")
    print(f"code relocs: {len(ext.code_relocs)}   data relocs: {len(ext.data_relocs)}")

    img = build_dll(ext.code, export_offsets, exe=True, uid2=UID2, uid3=UID3,
                    entry_point=ext.symbols[ENTRY_NAME] - ext.code_base,
                    stack_size=STACK_SIZE, heap_min=HEAP_MIN, heap_max=HEAP_MAX,
                    imports=import_list,
                    code_relocs=ext.code_relocs, code_base=ext.code_base,
                    data=ext.data, data_base=ext.data_base, bss_size=ext.bss_size,
                    data_relocs=ext.data_relocs,
                    code_reloc_types=ext.code_reloc_types,
                    data_reloc_types=ext.data_reloc_types)
    with open(out_path, "wb") as fh:
        fh.write(img)

    LS.write_linkstubs(out_path, [])
    print(f"\nWrote {out_path} ({len(img)} bytes)")
    result = check_image(img)
    print(format_result(result))
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

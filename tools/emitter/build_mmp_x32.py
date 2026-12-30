# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""build_mmp_x32 -- build a registered component from its REAL 2010 .mmp for the amd64 / x32 port, and (--arch
arm64 | x64, the ARCHES table below) for the 64-bit (LP64) ports: the same compile, a 64-bit back end (lp64link.py).

The x32 sibling of build_mmp.py (the ARM builder). Same registry (components.py), same .mmp parser
(mmp.py -- parsed with the SAME platform macros as the ARM build, so an mmp selects exactly the sources
that are already proven to compile), same provider rule (only LIBRARY-listed .defs become imports, euser
wins). What differs is the back end (runs on Linux with the x32 multilib GCC):

  * compile: the user-side line + the mmp's includes and macros + the codegen rules symcc taught the
    ARM side (no strict aliasing, keep null checks, no lifetime DSE, no thread-safe statics,
    per-function sections for --gc-sections)
  * entry/runtime: port/x64user xu_dll.cpp (UID3 at _E32Dll+12) or xu_exe.cpp, xu_image.cpp
    (__unimpl_export), xu_cxxrt.cpp, the image's own gcchelp.cpp operator new/delete, and for a
    DLL the REAL Dll::Tls/FileName (edllstub.lib: up_dll_tls.cpp, up_dll_file.cpp)
  * link: ld -m elf32_x86_64 -q --gc-sections with x32_dll.ld / x32_exe.ld; imports through
    devlink.make_veneers_x32; unresolved names -> `jmp __unimpl_export` stubs
  * image: e32image.build_dll(cpu=CPU_X86) + the .pcrel sidecar the XIP prelinker needs

.def names are EABI-mangled; x86_name() gives the amd64 spelling (va_list is the only delta).
Resources are arch-neutral: this builder compiles no resources. They are built once by the resource
step (build_mmp.py --rsc <key>, output below BUILD/rsc) and shared with the ARM build; the ROM
manifest generators pick them up from there.

Directories (paths.py): BUILD/x32img holds the images (+ .pcrel, .exports.json), BUILD/mmp-x32 the work
files. PHOREPOC_S4=1 uses BUILD/s4, PHOREPOC_QT48=1 BUILD/qt48 instead (providers resolve there first,
then from the plain images).

    python3 tools/emitter/build_mmp_x32.py <key> [<key> ...]
    python3 tools/emitter/build_mmp_x32.py --closure <key>     # + every registry dependency, providers first
    python3 tools/emitter/build_mmp_x32.py --all | --list-closure <key> | --list-closure-roms <key>
    python3 tools/emitter/build_mmp_x32.py --arch arm64 euser <key> ...  # 64-bit: euser first (its own recipe)
"""
from __future__ import annotations

import concurrent.futures as cf
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import time
import sys


def relink(target: str, link: str) -> None:
    """<link> -> <target>: made when missing, replaced when it points elsewhere (a build tree made under another checkout
    path: a CI layer image), left alone when it is no link. Parallel builds may race on it: either one's link stands."""
    try:
        if os.readlink(link) == target:
            return
        os.remove(link)
    except FileNotFoundError:
        pass
    except OSError:
        return
    os.makedirs(os.path.dirname(link), exist_ok=True)
    try:
        os.symlink(target, link)
    except FileExistsError:
        pass


HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from paths import OS_ROOT, BUILD, SYMBIAN, has_layer, prefix_maps, prune_gated, resolve as pathres           # noqa: E402
import mmp as MMP                                   # noqa: E402
import objcache as OC                               # noqa: E402
MMP.CPP = "cpp"                                     # same -undef -nostdinc run as the ARM build
# Some mmps `#include <vg\openvguids.hrh>` (backslash): a Linux cpp rejects that. Preprocess such a file from a
# with the original dir on -I.
_pp = MMP.preprocess
_BSLASH_INC = re.compile(r"^\s*#\s*include\s*[<\"][^>\"]*\\", re.M)
_INC_PATH = re.compile(r"^(\s*#\s*include\s*[<\"])([^>\"]*)", re.M)


def _preprocess(path, extra_defs=(), markers=False):
    # the mmp is read as the ARMV5 line (MARM, EABI ... are defined): PHOREPOC_X32 lets an mmp pick x32-only paths
    # (pheffmpeg: its FFmpeg media set's include dir)
    # the 64-bit builds also define PHOREPOC_LP64 and PHOREPOC_ARM64 / PHOREPOC_X64 (codecpack's per-architecture media sets)
    extra_defs = tuple(extra_defs) + ("-DPHOREPOC_X32",) + (("-DPHOREPOC_LP64", "-DPHOREPOC_" + ARCH.upper()) if LP64 else ())
    text = open(path, errors="replace").read()
    if not _BSLASH_INC.search(text):
        return _pp(path, extra_defs, markers=markers)
    fixed = _INC_PATH.sub(lambda m: m.group(1) + m.group(2).replace("\\", "/"), text)
    tmp = os.path.join("/tmp/mmpfix", path.lstrip("/"))
    os.makedirs(os.path.dirname(tmp), exist_ok=True)
    open(tmp, "w", newline="\n").write(fixed)
    out = _pp(tmp, tuple(extra_defs) + ("-I", os.path.dirname(path)), markers=markers)
    return out.replace('"/tmp/mmpfix/', '"/') if markers else out


MMP.preprocess = _preprocess
import components as C                              # noqa: E402
import case_shim as CS                               # noqa: E402
import devlink                                      # noqa: E402
import e32image                                     # noqa: E402
import elf                                          # noqa: E402
from euser_def import DefMap, own_def_gaps, parse_def   # noqa: E402
STRINGTABLE_PL = os.path.join(MMP.BASE, "oss.FCL.sf.os.ossrv", "lowlevellibsandfws", "apputils",
                              "stringtools", "stringtable.pl")

PORT = os.path.join(OS_ROOT, "toolchain", "x32")                    # port_prelude.h, x64user/ ... (core: the x32 runtime)
XU = os.path.join(PORT, "x64user")
# runtime names the toolchain's archives reference that no provider exports: xu_rtnames.cpp defines them (-DRT_<value>)
RT_NAMES = {"__stack_chk_fail": "stack_chk_fail", "abort": "abort", "nan": "nan"}
# the board's variant.mmh (board-specific mmps such as the key map #include it)
MMP_DEFS = ("-I", os.path.join(OS_ROOT, "board"))
# PHOREPOC_S4=1 (Symbian^4): a SEPARATE output root -- work files and images go to BUILD/s4, while providers
# resolve there first and then from the plain images (one OS, built once).
# PHOREPOC_QT48=1 (the Qt 4.8 set): its own root BUILD/qt48; the Qt 4.7 images in BUILD/s4 stay untouched.
S4 = os.environ.get("PHOREPOC_S4") == "1"
S4_BUILD = os.path.join(BUILD, "qt48" if os.environ.get("PHOREPOC_QT48") == "1" else "s4")
WORK_ROOT = os.path.join(S4_BUILD if S4 else BUILD, "mmp-x32")
IMG = os.path.join(BUILD, "x32img")                 # the plain images (providers)
IMG_OUT = os.path.join(S4_BUILD, "x32img") if S4 else IMG
CASEFIX = os.path.join(BUILD, "casefix")
CASEFIX_FLAGS = ["-idirafter", CASEFIX] if os.path.isdir(CASEFIX) else []
# last of all: the Symbian source root, so our files can include an unmodified source file as <symbian-2010/...>
# (never a path relative to a checkout layout)
CASEFIX_FLAGS += ["-idirafter", SYMBIAN]


def img_dir(rom: str) -> str:
    """Where a provider image lives: the S^4 output first (that build), else the plain images."""
    if S4 and os.path.isfile(os.path.join(IMG_OUT, rom)):
        return IMG_OUT
    return IMG


STUB = "__unimpl_export"
# ld rewrites .eh_frame (drops / merges entries) but leaves the --emit-relocs entries behind: an eh module's objects get the
# section renamed so the link script can place it verbatim (x32_dll_eh.ld / x32_exe_eh.ld, as cxxrt's recipes do for archives)
EH_RENAME = ".eh_frame=.ph_eh_frame,alloc,load,readonly,data,contents"
EH_RENAME_ON = os.environ.get("X32_EH_RENAME") == "1"   # (off: ld.lld keeps .eh_frame consistent with comdat discards itself)
SUPCXX = "/usr/lib/gcc/x86_64-linux-gnu/13/x32/libsupc++.a"   # the x32 multilib (GCC 13, Ubuntu 24.04)
JOBS = int(os.environ.get("MMP_JOBS", str(os.cpu_count() or 8)))
DEFAULT_STACK = 0x5000

KHS = pathres("baseline/kernelhwsrv")               # the kernelhwsrv checkout
EKA = os.path.join(KHS, "kernel", "eka")
FS = os.path.join(KHS, "userlibandfileserver", "fileserver")

# The user-side compile line, plus symcc's codegen rules.
def env_libs(key: str) -> list:
    """X32_LIBS="<key>:<lib>[,<key>:<lib>...]" -- extra LIBRARY entries for a diagnostic build, the companion of
    X32_DEFS: e.g. X32_DEFS=hspsthemeserver:HSPS_LOG_ACTIVE needs X32_LIBS=hspsthemeserver:hspstools.lib (its mmp
    never links the log bus)"""
    return [d.split(":", 1)[1] for d in os.environ.get("X32_LIBS", "").split(",")
            if ":" in d and d.split(":", 1)[0] == key]


BASE_FLAGS = ["-mx32", "-ffreestanding", "-fno-pic", "-fno-stack-protector", "-nostdinc",
              "-std=gnu++03", "-fno-exceptions", "-fno-rtti", "-fpermissive", "-w", "-masm=intel", "-O2",
              "-fno-builtin", "-fno-tree-loop-distribute-patterns", "-fshort-wchar",
              "-fno-access-control", "-fno-threadsafe-statics", "-fno-strict-aliasing",
              "-fno-delete-null-pointer-checks", "-fno-lifetime-dse", "-fno-short-enums", "-fcheck-new",
              "-ffunction-sections", "-fdata-sections", "-fcf-protection=none",
              # `TPckg<TInt> p(x.MaxLength()); ... SendReceive(.., &p)` -- TPckg keeps the ADDRESS
              # of a temporary that is dead by the IPC. RVCT left such slots alone; GCC reuses them and the
              # server reads garbage. ~20 sites across the tree (skins, tz, alarms, ESOCK,
              # nifman, contacts...). named_vars = never reuse a temporary's slot: the RVCT behaviour, no
              # source change. (Named locals still share slots.)
              "-fstack-reuse=named_vars"] + prefix_maps()
BASE_DEFS = ["-D__CPU_X86", "-D__GCC32__", "-D__EPOC32__", "-D__SYMBIAN32__", "-D_UNICODE",
             "-D__NO_CLASS_CONSTS__", "-DSYMBIAN_ENABLE_64_BIT_FILE_SERVER_API",
             "-D__IEEE_LITTLE_ENDIAN"]   # libc machine/ieeefp.h knows __i386__ and __arm__, not x86-64
# toolchain/overlay FIRST: the modern-GCC fixes that are not ARM-specific -- TTrap::Trap declared
# returns_twice (else -O2 keeps TRAP-crossing locals in registers and a Leave restores stale
# values) and the _LIT_SECURE_ID temporary-reference fix. See the two files.
BASE_INCS = ["-I", os.path.join(OS_ROOT, "toolchain", "overlay"), "-I", XU, "-I", os.path.join(EKA, "include"),
             "-I", os.path.join(EKA, "euser"), "-I", os.path.join(EKA, "common"),
             "-I", os.path.join(KHS, "halservices", "hal", "inc"),
             "-I", os.path.join(OS_ROOT, "toolchain", "kinc"),
             "-I", os.path.join(OS_ROOT, "toolchain", "generated"), "-I", PORT] + CASEFIX_FLAGS
PRE = ["-include", os.path.join(PORT, "port_prelude.h"), "-include", "e32def.h"]


def _arch_arg() -> str:
    """--arch <name> anywhere on the command line (default x32), taken out of sys.argv."""
    if "--arch" in sys.argv:
        i = sys.argv.index("--arch")
        a = sys.argv[i + 1]
        del sys.argv[i:i + 2]
        return a
    return "x32"


# The architectures this driver builds for. Registry, .mmp parsing, sources, defines and the code-generation rules
# above are the same for all of them; an entry names only what the CPU and the ABI force: the compiler, the machine
# options, the CPU macro, the user runtime (core os/toolchain/<runtime>) and the output directories. x32 links to an
# E32Image (the code below); the 64-bit (LP64) ones link -shared and pack a 64-bit image (lp64link.py, p64image.py).
ARMV8A = ["-mcpu=cortex-a53", "-mno-outline-atomics"]     # arm64's ISA level: ARMv8.0-A (no LSE atomics), here only
ARCHES = {
    "x32": dict(prefix="", machine=["-mx32"], cpu="-D__CPU_X86", lp64=False, out="x32"),
    # 32-bit IA-32 PCs: the x32 path (E32Image, the same registry and runtime), with the 2010 IA-32 back end where the
    # amd64 one differs -- see the I686 block below
    "i686": dict(prefix="", machine=["-m32", "-march=i686"], cpu="-D__CPU_X86", lp64=False, out="i686"),
    "x64": dict(prefix="", machine=["-m64", "-mno-red-zone", "-mcmodel=large"], cpu="-D__CPU_X86", lp64=True,
                out="x64", runtime="x64"),
    "arm64": dict(prefix="aarch64-linux-gnu-", machine=ARMV8A + ["-mcmodel=large"], cpu="-D__CPU_ARM64", lp64=True,
                  out="arm64", runtime="arm64"),
}
ARCH = _arch_arg()
if ARCH not in ARCHES:
    raise SystemExit(f"--arch {ARCH}: one of {', '.join(ARCHES)}")
A = ARCHES[ARCH]
CC = A["prefix"] + "gcc"
LP64 = A["lp64"]
I686 = ARCH == "i686"
LD_EMUL = "elf_i386" if I686 else "elf32_x86_64"       # ld -m: the ELF flavour of the 32-bit link
AS_MACHINE = A["machine"] if I686 else ["-mx32"]       # gcc flags for the generated .S (veneers, stubs)
if I686:
    # -m32 for -mx32; __X86__ selects the IA-32 code of the 2010 headers (cpudefs.h: __NAKED__, the machine-coded
    # mem functions). core os/toolchain/i686 comes first: its cpudefs.h (GCC naked functions on x86) and the
    # IA-32 atomics/helper headers (kernel/eka/common/x86). No amd64 exec-stub shadow (x64user's u32exec.h): the 2010
    # u32exec.h is IA-32's own.
    I686_DIR = os.path.join(OS_ROOT, "toolchain", "i686")
    # the 64-bit division helpers GCC calls that the 2010 IA-32 entry runtime (uc_exe/uc_dll.cia) lacks: __udivmoddi4,
    # __divmoddi4 (quotient + remainder at once) -- pulled from libgcc.a only where still undefined (sqlsrv crashed in a stub)
    # A copy WITHOUT _ctors.o: that member defines __CTOR_LIST__/__DTOR_LIST__ as .bss commons, and uc_dll/uc_exe
    # reference both, so the archive answered them before the linker script's PROVIDE (= __init_array_start - 4) did:
    # every DLL then carried writable static data and failed (estlib, libz, freetype ..., 2026-12-04).
    def _i686_libgcc() -> str:
        src = subprocess.run(["gcc", "-m32", "-print-libgcc-file-name"], capture_output=True, text=True).stdout.strip()
        dst = os.path.join(BUILD, "libgcc-i686-noctors.a")
        if not os.path.exists(dst) or os.path.getmtime(dst) < os.path.getmtime(src):
            tmp = dst + ".tmp"
            shutil.copyfile(src, tmp)
            subprocess.run(["ar", "d", tmp, "_ctors.o"], check=True)
            os.replace(tmp, dst)
        return dst
    I686_LIBGCC = [_i686_libgcc()]
    BASE_FLAGS = [x for f in BASE_FLAGS for x in (A["machine"] if f == "-mx32" else [f])] + ["-fno-use-cxa-atexit"]
    BASE_DEFS = BASE_DEFS + ["-D__X86__"]
    BASE_INCS = (["-I", os.path.join(I686_DIR, "include"), "-I", os.path.join(EKA, "common", "x86")] +
                 [x for i, x in enumerate(BASE_INCS) if not (x == XU or (x == "-I" and i + 1 < len(BASE_INCS)
                                                                        and BASE_INCS[i + 1] == XU))])
    SUPCXX = os.path.join(BUILD, "ehrt-i686", "libsupc++.a")     # non-PIC: tools/toolchain/build_ehrt_lp64.sh i686
    WORK_ROOT = os.path.join(S4_BUILD if S4 else BUILD, "mmp-i686")
    IMG = os.path.join(BUILD, "i686img")
    IMG_OUT = os.path.join(S4_BUILD, "i686img") if S4 else IMG
if LP64:
    # the LP64 type model (e32def.h) and the user-side kernel headers' and euser sources' LP64 fixes, as whole-file
    # shims (core os/toolchain/shims/lp64_eka, the kernel/eka layout): their include dir goes in front of the kernel's
    LP64_SHIMS = os.path.join(OS_ROOT, "toolchain", "shims", "lp64_eka")
    RUNTIME = os.path.join(OS_ROOT, "toolchain", A["runtime"])
    x86 = A["cpu"] == "-D__CPU_X86"
    BASE_FLAGS = [x for f in BASE_FLAGS for x in (A["machine"] if f == "-mx32" else [f])
                  if x86 or x not in ("-masm=intel", "-fcf-protection=none")]
    # no __cxa_atexit / guard runtime on Symbian; the hand-written exec stubs return through asm (no IPA guesses)
    BASE_FLAGS += ["-fno-use-cxa-atexit", "-fno-ipa-pure-const", "-fomit-frame-pointer"]
    if not x86:
        # the compiler's own headers (arm_neon.h: __ARM_NEON is always defined on AArch64) as the LAST fallback, as the
        # 32-bit ARM build's symcc has them: -nostdinc keeps every libc and Symbian header in front of them
        _ginc = subprocess.run([CC, "-print-file-name=include"], capture_output=True, text=True).stdout.strip()
        if os.path.isdir(_ginc):
            BASE_FLAGS += ["-idirafter", _ginc]
    BASE_DEFS = [A["cpu"] if d == "-D__CPU_X86" else d for d in BASE_DEFS]
    _overlay = os.path.join(OS_ROOT, "toolchain", "overlay")
    # (x32's order: the overlay, the x86 user runtime, then the kernel's: BASE_INCS[4:]) -- the shims after the overlay,
    # which #include_next's its e32cmn.h
    # a source the runtime includes as <kernelhwsrv/kernel/eka/...> (x64user's xu_mem.cpp): its shim first, through a
    # link in the build tree
    LP64_INC = os.path.join(BUILD, "lp64-inc")
    _eka_link = os.path.join(LP64_INC, "kernelhwsrv", "kernel", "eka")
    relink(LP64_SHIMS, _eka_link)
    # exported headers' LP64 shims (lp64_inc, flat like epoc32/include) come before the mmps' system include dirs;
    # other sources' LP64 shims (lp64_src, by their path in the Symbian source) replace them in the source list
    LP64_HDRS = os.path.join(OS_ROOT, "toolchain", "shims", "lp64_inc")
    LP64_SRCS = os.path.join(OS_ROOT, "toolchain", "shims", "lp64_src")
    # the architecture's runtime before the shared x86 user runtime: a header of the same name there is the
    # architecture's own (x64's u32exec.h, the LP64 exec stubs: full 64-bit argument registers)
    BASE_INCS = (["-I", _overlay, "-I", LP64_INC, "-I", LP64_HDRS, "-I", RUNTIME] + (["-I", XU] if x86 else []) +
                 ["-I", os.path.join(LP64_SHIMS, "include"), "-I", os.path.join(LP64_SHIMS, "generated")] + BASE_INCS[4:])
    if os.path.isfile(os.path.join(RUNTIME, "cpu.h")):
        PRE = ["-include", os.path.join(PORT, "port_prelude.h"), "-include", os.path.join(RUNTIME, "cpu.h"),
               "-include", "e32def.h"]
    # the helpers the LP64 source shims use (core os/toolchain/user64/lp64_helpers.h), after the type model
    _helpers = os.path.join(OS_ROOT, "toolchain", "user64", "lp64_helpers.h")
    if os.path.isfile(_helpers):
        PRE = PRE + ["-include", _helpers]
    WORK_ROOT = os.path.join(BUILD, "mmp-" + A["out"])
    IMG = IMG_OUT = os.path.join(BUILD, A["out"] + "img")


def lp64_flags_view(flags: list) -> list:
    """Every include dir and force-included file of a compile line through the LP64 views (lp64_dir, lp64_source); casefix
    gets its LP64 copies in front. The registry build's compile line and openc_cflags.py's (a layer's own C build) both."""
    out = []
    for i, f in enumerate(flags):
        prev = flags[i - 1] if i else ""
        if f.startswith("-I") and len(f) > 2:
            f = "-I" + lp64_dir(f[2:])
        elif f.startswith("-iquote") and len(f) > 7:
            f = "-iquote" + lp64_dir(f[7:])
        elif prev in ("-I", "-iquote"):
            f = lp64_dir(f)
        elif prev == "-include":
            f = lp64_source(f)
        if f == CASEFIX and prev == "-idirafter":     # the LP64 copies of casefix's targets come first
            out += [lp64_casefix(), "-idirafter"]
        out.append(f)
    return out


def lp64_source(src: str) -> str:
    """A source in a directory that has LP64 copies (shims/lp64_eka for kernel/eka, shims/lp64_src for the rest of the
    Symbian source, shims/lp64_shims for core's own shims) compiles from that directory's view (lp64_dir), where the
    copies replace the originals and the other files of the directory sit beside them. A registry source from the x86
    runtime (os/toolchain/x32/x64user: xu_setjmp.cpp, the libc vfscanf wrapper) that the architecture's own runtime
    dir has under the same name compiles from there (the AArch64 setjmp and va_list)."""
    if I686 and os.path.dirname(src) == XU and os.path.isfile(os.path.join(I686_DIR, os.path.basename(src))):
        return os.path.join(I686_DIR, os.path.basename(src))      # IA-32: core os/toolchain/i686 has its own copy
    if not LP64:
        return src
    if os.path.dirname(src) == XU and os.path.isfile(os.path.join(RUNTIME, os.path.basename(src))):
        return os.path.join(RUNTIME, os.path.basename(src))
    d = lp64_dir(os.path.dirname(src))
    return os.path.join(d, os.path.basename(src)) if d != os.path.dirname(src) else src


def _lp64_views():
    """(original root, LP64 copies, view) per tree, the most specific first: kernel/eka (shims/lp64_eka), the Symbian
    source (shims/lp64_src), the exported headers (shims/lp64_inc over <build>/epoc32/include: a component that puts
    a subdirectory such as epoc32/include/libc on its include path sees that directory's shims too) and core's own
    source shims, os/toolchain/shims (shims/lp64_shims: the 64-bit copies of a 32-bit shim). Also: the symbian-2010
    tree's own kernelhwsrv copy, which some user-side code builds from (rpipe, ewsrv, eshell, the FAT file systems),
    reads the same kernel/eka copies; and the export tree <build>/epoc32/tree (headers exported to a path outside
    epoc32/include) takes the copies of the sources it was exported from (_lp64_tree_copies)."""
    shims = os.path.join(OS_ROOT, "toolchain", "shims")
    v = os.path.join(BUILD, "lp64-view-" + A["out"])      # one per architecture: two arches may build at once
    eka2010 = os.path.join(SYMBIAN, "symbian-2010", "oss.FCL.sf.os.kernelhwsrv", "kernel", "eka")
    return [(EKA, LP64_SHIMS, os.path.join(v, "eka")),
            (eka2010, LP64_SHIMS, os.path.join(v, "eka2010")),
            (SYMBIAN, LP64_SRCS, os.path.join(v, "src")),
            (os.path.join(BUILD, "epoc32", "include"), LP64_HDRS, os.path.join(v, "inc")),
            (os.path.join(BUILD, "epoc32", "tree"), os.path.join(v, "tree-copies"), os.path.join(v, "tree")),
            (shims, os.path.join(shims, "lp64_shims"), os.path.join(v, "shims"))]


def _lp64_tree_copies() -> None:
    """<view>/tree-copies: for each file of <build>/epoc32/tree (a verbatim export) whose content is that of a Symbian
    source with an LP64 copy (shims/lp64_src), a link to the copy at the same path. Made once per build."""
    import hashlib
    out = os.path.join(BUILD, "lp64-view-" + A["out"], "tree-copies")
    tree = os.path.join(BUILD, "epoc32", "tree")
    if os.path.isdir(out):
        shutil.rmtree(out)
    os.makedirs(out)
    if not os.path.isdir(tree) or not os.path.isdir(LP64_SRCS):
        return
    def h(p):
        with open(p, "rb") as fh:
            return hashlib.sha1(fh.read()).hexdigest()
    by_name = {}
    for r, _d, fs in os.walk(LP64_SRCS):
        for f in fs:
            c = os.path.join(r, f)
            orig = os.path.join(SYMBIAN, os.path.relpath(c, LP64_SRCS))
            if os.path.isfile(orig):
                by_name.setdefault(f.lower(), {})[h(orig)] = c
    for r, _d, fs in os.walk(tree):
        for f in fs:
            cands = by_name.get(f.lower())
            p = os.path.join(r, f)
            if cands and not os.path.islink(p):
                c = cands.get(h(p))
                if c:
                    dst = os.path.join(out, os.path.relpath(p, tree))
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    os.symlink(c, dst)


_LP64_CASEFIX = []


def lp64_casefix() -> str:
    """<view>/casefix: casefix's links (a header under another spelling, or found outside the component's include
    path) whose target has an LP64 copy, pointing at the copy. On the include path just before casefix."""
    if _LP64_CASEFIX:
        return _LP64_CASEFIX[0]
    lp64_dir(BUILD)                         # (the tree copies first)
    out = os.path.join(BUILD, "lp64-view-" + A["out"], "casefix")
    if os.path.isdir(out):
        shutil.rmtree(out)
    os.makedirs(out)
    views = _lp64_views()
    # the links sit at the top and in subdirectories (casefix/EGL/egltypes.h for <EGL/egltypes.h>)
    links = []
    for d, dirs, files in (os.walk(CASEFIX) if os.path.isdir(CASEFIX) else []):
        links += [os.path.join(d, n) for n in files + dirs if os.path.islink(os.path.join(d, n))]
    for p in links:
        t = os.path.normpath(os.path.join(os.path.dirname(p), os.readlink(p)))
        for orig_root, copies, _view in views:
            if t.startswith(orig_root + os.sep):
                c = os.path.join(copies, os.path.relpath(t, orig_root))
                if os.path.isfile(c):
                    dst = os.path.join(out, os.path.relpath(p, CASEFIX))
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    os.symlink(c, dst)
                break
    _LP64_CASEFIX.append(out)
    return out


def _lp64_view(orig_root: str, copies: str, view: str) -> str:
    """<view>: <orig_root> with the LP64 copies of <copies> laid over it. Each directory on the way to a copy is a real
    directory whose other entries link to the originals, so a source compiled from there includes the copied headers
    beside it (quoted includes search the includer's own directory first), and relative includes (../inc/...) stay
    inside the view. Made once per build tree, from the copies' tree."""
    stamp = os.path.join(view, ".shims")
    have = sorted(os.path.relpath(os.path.join(r, f), copies) for r, _d, fs in os.walk(copies) for f in fs)
    dirs = {""}
    for f in have:
        d = os.path.dirname(f)
        while d:
            dirs.add(d)
            d = os.path.dirname(d)
    # the view is made again when the copies change or an original directory on the way gains or loses an entry
    # (headers the resource pass generates into epoc32/include, say), or the trees moved: the view's links are absolute,
    # and a build tree handed on to another checkout path (a CI layer image) would keep links into the old one
    sig = "\n".join([f"root {orig_root}", f"copies {copies}"] + have + [f"{d or '.'}: {len(os.listdir(os.path.join(orig_root, d)))}" for d in sorted(dirs)
                            if os.path.isdir(os.path.join(orig_root, d))])
    if os.path.isfile(stamp) and open(stamp).read() == sig:
        return view
    if os.path.isdir(view):
        shutil.rmtree(view)
    for d in sorted(dirs):
        os.makedirs(os.path.join(view, d), exist_ok=True)
        orig = os.path.join(orig_root, d)
        names = set(os.listdir(orig)) if os.path.isdir(orig) else set()
        names |= set(os.listdir(os.path.join(copies, d))) if os.path.isdir(os.path.join(copies, d)) else set()
        for n in sorted(names):
            r = os.path.join(d, n)
            if r in dirs:
                continue
            shim = os.path.join(copies, r)
            os.symlink(shim if os.path.isfile(shim) else os.path.join(orig, n), os.path.join(view, r))
    open(stamp, "w").write(sig)
    return view


_LP64_MADE = set()


def lp64_dir(d: str) -> str:
    """A directory as the 64-bit builds see it: its view (_lp64_view) when LP64 copies exist in it or below it, else
    itself. x32 builds: always itself."""
    if not LP64:
        return d
    n = os.path.normpath(d) if d else d
    if not _LP64_MADE:
        _LP64_MADE.add("tree-copies")
        _lp64_tree_copies()
    for orig_root, copies, view in _lp64_views():
        if n != orig_root and not n.startswith(orig_root + os.sep):
            continue
        rel = os.path.relpath(n, orig_root)
        if not os.path.isdir(os.path.join(copies, rel)):
            return d
        if view not in _LP64_MADE:
            _lp64_view(orig_root, copies, view)
            _LP64_MADE.add(view)
        return os.path.normpath(os.path.join(view, rel))
    return d

# name -> (rom name, def path, export-sidecar path)
BUILTIN = {
    "euser": ("euser.dll", os.path.join(EKA, "eabi", "euseru.def"),
              os.path.join(BUILD, "euser-x32", "euser_exports.json")),
    "efsrv": ("efsrv.dll", os.path.join(FS, "eabi", "efsrvu.def"),
              os.path.join(BUILD, "efsrv-x32", "efsrv_exports.json")),
    "hal": ("hal.dll", os.path.join(KHS, "halservices", "hal", "eabi", "halu.def"),
            os.path.join(BUILD, "hal-x32", "hal_exports.json")),
    "efile": ("efile.exe", os.path.join(FS, "eabi", "efileu.def"),
              os.path.join(BUILD, "efile-x32", "efile_exports.json")),
}
EUSER_EXTRA = ["_ZN5TTrap4TrapERi", "_ZN5TTrap6UnTrapEv"]     # build_euser_x32.EXTRA_EXPORTS
VA_ALIAS = ("St9__va_list", "P13__va_list_tag")               # build_euser_x32.X86_ALIAS


def portable_flags(flags: list[str]) -> list[str]:
    """The registry's ARM `flags` minus the machine options (-m...): what is left -- include paths,
    -include'd prefix files, -D/-U, -f codegen switches -- means the same on x32 (hnengine's
    -I.../xml/dom was lost when the x32 line ignored `flags` altogether)."""
    out, skip = [], False
    for i, f in enumerate(flags):
        if skip:
            skip = False
            continue
        if f.startswith("-m"):
            if f in ("-mcpu", "-march", "-mfpu", "-mfloat-abi"):
                skip = True
            continue
        out.append(f)
    return out


def mmp_of(comp) -> str:
    return comp.get("x32_mmp", comp["mmp"])


def x86_name(name: str) -> str:
    # RVCT mangles an extern "C" FUNCTION TYPE with a 'Y' after the 'F' (Itanium's optional marker); GCC
    # never emits it -- Qt's qHBNewFace(void*, HB_GetFontTableFunc) is `...PvPFY8HB_Error...` in the frozen .def,
    # `...PvPF8HB_Error...` here, so neither the export nor QtGui's import ever matched (EUSRNIMP)
    # a va_list taken BY REFERENCE (RFileLogger::WriteFormat(..., VA_LIST& aList)): ARM's `RSt9__va_list` is amd64's
    # reference to the one-element array, `RA1_13__va_list_tag` (the by-value form decays to a pointer, VA_ALIAS)
    if I686:                            # IA-32: va_list is char* (`Pc`), a reference to it `RPc`
        return re.sub(r"(?<=[PR])FY", "F", name.replace("St9__va_list", "Pc"))
    return re.sub(r"(?<=[PR])FY", "F", name.replace("RSt9__va_list", "RA1_13__va_list_tag").replace(*VA_ALIAS))


LD = "ld" if os.environ.get("X32_LD") == "bfd" or not shutil.which("ld.lld") else "ld.lld"


def run(cmd, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", **kw)


def nm(mode: str, *files: str) -> set[str]:
    out = run(["nm", mode, *files]).stdout
    names = set()
    for line in out.splitlines():
        p = line.split()
        if mode == "--defined-only":
            if len(p) == 3 and p[1] in ("T", "W", "R", "D", "B", "V"):
                names.add(p[2])
        elif p:
            names.add(p[-1])
    return names


RETURN_CENSUS = os.environ.get("X32_RETURN_CENSUS")   # a report path: opt-in, see return_census()


def return_census(src: str, flags: list[str]) -> None:
    """Falling off the end of a non-void function is undefined; GCC treats that end as unreachable
    and deletes code on the way to it (Speed dial's CreateIndexIconsL lost its loop exit), RVCT just
    returned garbage. The build runs with -w: re-run the TU syntax-only with -Wreturn-type and append
    every such site to the report. The same for a reference to a temporary or a local (-Wreturn-local-addr): GCC returns
    a null reference there (the MMS server read its folder name from address 0), RVCT handed out the dead stack slot.
    Opt-in (X32_RETURN_CENSUS=<file>); a normal build is unchanged."""
    cmd = [CC, *[f for f in flags if f != "-w"], "-fsyntax-only", "-Wno-all", "-Wreturn-type", "-Wreturn-local-addr", src]
    r = run(cmd, cwd=BUILD)
    hits, where = [], ""
    for l in (r.stdout + r.stderr).splitlines():
        if ": In " in l and l.endswith(":"):
            where = l.split(": In ", 1)[1][:-1]     # "member function 'const TDesC& CMmsSettings::LocalModeIn()'": a macro hides the place
        elif "control reaches end of non-void function" in l or "no return statement in function" in l or "[-Wreturn-local-addr]" in l:
            hits.append(f"{l} | {where} | {src}")
    if hits:
        with open(RETURN_CENSUS, "a") as fh:
            fh.write("\n".join(hits) + "\n")


IMPLICIT_CENSUS = os.environ.get("LP64_IMPLICIT_CENSUS")   # a report path: opt-in, see implicit_census()


def implicit_census(src: str, flags: list[str]) -> None:
    """A C call with no prototype in scope is compiled as returning int: on a 64-bit build the returned pointer is cut
    to 32 bits (NetSurf's engine called hlcache_handle_get_url undeclared and faulted on the address). The build runs
    with -w, which also silences -Werror=implicit-function-declaration (GCC 13): re-run each C TU syntax-only with
    those warnings and append every site to the report. Opt-in (LP64_IMPLICIT_CENSUS=<file>), C sources only."""
    if not src.endswith(".c"):
        return
    cmd = [CC, *[f for f in flags if f != "-w"], "-fsyntax-only", "-Wno-all",
           "-Wimplicit-function-declaration", "-Wint-conversion", src]
    r = run(cmd, cwd=BUILD)
    hits = [l for l in (r.stdout + r.stderr).splitlines()
            if "implicit declaration of function" in l or "[-Wint-conversion]" in l]
    if hits:
        with open(IMPLICIT_CENSUS, "a") as fh:
            fh.write("\n".join(hits) + "\n")


CAST_CENSUS = os.environ.get("LP64_CAST_CENSUS")   # a report path: opt-in, see cast_census()


def cast_census(src: str, flags: list[str]) -> None:
    """An address put into a TInt is cut to 32 bits on a 64-bit build: -fpermissive turns the compiler's error into a
    warning and -w hides it (the MP3 controller handed its codec half an address, every MP3 file ended with an error).
    Re-run each TU syntax-only and append every such cast, and every cast of a smaller integer back to an address, to
    the report. Many are harmless (keys, trace output): to be read by hand. Opt-in (LP64_CAST_CENSUS=<file>).
    phe_recast.h: GCC never warns about reinterpret_cast, so it becomes a function with a C cast in it (the home screen's
    soft keys ignored every touch on 64 bit)."""
    cmd = [CC, *[f for f in flags if f != "-w"], "-fsyntax-only", "-Wno-all", "-Wint-to-pointer-cast", src]
    if src.endswith(".c"):
        cmd.insert(-1, "-Wpointer-to-int-cast")
    else:
        cmd[-1:-1] = ["-include", os.path.join(os.path.dirname(os.path.abspath(__file__)), "phe_recast.h")]
    shim = os.path.join(CASESHIM, hashlib.sha1(" ".join(flags).encode()).hexdigest()[:12])
    if local_case_shim(src, flags, shim):
        cmd[1:1] = ["-I", shim]
    for _ in range(CS.ROUNDS):
        r = run(cmd, cwd=BUILD)
        if r.returncode == 0 or not case_shim(r.stderr, src, flags, shim):
            break
        if shim not in cmd:
            cmd[1:1] = ["-I", shim]
    hits, at = [], ""
    for l in (r.stdout + r.stderr).splitlines():
        if "required from here" in l:
            at = l.split(" required from here")[0].strip()
        elif "loses precision" in l or "int-to-pointer-cast]" in l or "pointer-to-int-cast]" in l:
            hits.append(f"{at} warning: reinterpret_cast to pointer from integer of different size" if "phe_recast.h" in l
                        else l)
    if r.returncode:
        hits.append(f"NOT CHECKED {src}")
    if hits:
        with open(CAST_CENSUS, "a") as fh:
            fh.write("\n".join(hits) + "\n")


def compile_one(src: str, obj: str, flags: list[str]) -> tuple[str, int, str]:
    if RETURN_CENSUS:
        return_census(src, flags)
    if IMPLICIT_CENSUS:
        implicit_census(src, flags)
    if CAST_CENSUS:
        cast_census(src, flags)
    cmd = [CC, *flags, "-c", src, "-o", obj, "-MMD", "-MF", obj + ".d"]
    # up to date = the same compiler, command and file contents as when the object was made (objcache.py)
    key = OC.make_key(CC, [CC, *flags, "-c", src])
    why = OC.check(obj, key)
    OC.count(why)
    if not why:
        return src, 0, ""
    # the container's filesystem is neither. On "No such file", resolve the name that way against
    # this compile's include path and retry with a shim dir of symlinks .
    # The shim goes FIRST (a backslash name is EINVAL on the bind mount, which ends the search) and
    # is per include-path configuration, so a name resolved for one component shadows no other's.
    shim = os.path.join(CASESHIM, hashlib.sha1(" ".join(flags).encode()).hexdigest()[:12])
    if local_case_shim(src, flags, shim):
        cmd = cmd[:1] + ["-I", shim] + cmd[1:]
    r = run(cmd, cwd=BUILD)
    for _ in range(CS.ROUNDS):
        if r.returncode == 0:
            break
        if not case_shim(r.stderr, src, flags, shim):
            break
        if shim not in cmd:
            cmd = cmd[:1] + ["-I", shim] + cmd[1:]
        r = run(cmd, cwd=BUILD)
    if r.returncode == 0:
        OC.record(obj, key)
    elif os.environ.get("X32_FULLERR"):
        # (the command itself, to rerun one TU by hand: -E, -H, -dM ...)
        return src, r.returncode, "$ " + " ".join(cmd) + "\n" + r.stdout + r.stderr
    return src, r.returncode, r.stdout + r.stderr


CASESHIM = "/tmp/caseshim"                      # container-local: symlinks do not survive the bind mount


def local_case_shim(src: str, flags: list[str], shim: str) -> bool:
    """The component's own headers under casefix's other spellings (case_shim.py)."""
    epoc = (os.path.join(BUILD, "epoc32"),)
    if LP64:        # the view of epoc32/include is epoc32 too (case_shim leaves the exported headers to casefix)
        epoc += (os.path.join(BUILD, "lp64-view-" + A["out"], "inc"),)
    return CS.make(os.path.dirname(os.path.join(BUILD, src)), CS.include_dirs(flags, BUILD), shim, CASEFIX, epoc)


def case_shim(stderr: str, src: str, flags: list[str], shim: str) -> bool:
    """Link each "No such file" include a case-insensitive lookup finds into the shim (case_shim.py)."""
    return CS.missing(stderr, src, flags, shim, BUILD)


# LIBRARY names the release uses but never builds, and the DLL that really provides what their users
# import. aknlayout.lib (S60's layout import library; no mmp anywhere in the release): its users' only
# import is CdlEngine::GetFunction, called by the Layout_Meta_Data / layout .cdl.h inlines -- which lives
# in cdlengine.dll (Speed dial's status pane, the SMIL player, the ITU-T keypad, the FEP UI)
LIB_ALIASES = {"aknlayout": "cdlengine", "mpm": "mpmclient"}
if os.environ.get("PHOREPOC_QT48") == "1":
    LIB_ALIASES["qtmain"] = "qt48_main"     # the STATICLIBRARY every Qt program links (static_archive below)
    LIB_ALIASES.update({m: "qt48_" + m[2:] for m in ("qtcore", "qtgui", "qtnetwork", "qtsvg", "qtsql", "qtxml", "qtscript", "qtdeclarative", "qtmultimediakit")})


def provider_maps(libs):
    """name -> (rom, ordinal) over the LIBRARY list (euser last = wins) + DATA-export names +
    rom -> export sidecar (for the stub check)."""
    global STUBBED_LIBS
    STUBBED_LIBS = []
    order, data_names = [], set()
    stems = [lib.rsplit(".", 1)[0].lower() for lib in libs]
    libs = [LIB_ALIASES.get(s, s) + ".lib" if s in LIB_ALIASES and LIB_ALIASES[s] not in stems else lib
            for s, lib in zip(stems, libs)]
    for lib in libs:
        stem = lib.rsplit(".", 1)[0].lower()
        if stem in BUILTIN:
            rom, defp, side = BUILTIN[stem]
        elif stem in C.COMPONENTS:
            m = MMP.parse(os.path.join(MMP.BASE, mmp_of(C.COMPONENTS[stem])), MMP_DEFS)
            rom = C.rom_name(stem, m.targettype)
            defp = (MMP.nocase(os.path.join(MMP.BASE, C.COMPONENTS[stem]["def"])) or os.path.join(MMP.BASE, C.COMPONENTS[stem]["def"])
                    if "def" in C.COMPONENTS[stem] else m.def_path())
            side = os.path.join(img_dir(rom), rom + ".exports.json")
            if not os.path.isfile(os.path.join(img_dir(rom), rom)):
                # registered but not built (it failed, or is not reached yet): binding to its .def
                # would put an import of a DLL that does not exist into this image, and the loader
                # (rombuild's prelink first) refuses the WHOLE image. Stub instead: only the calls
                # that actually run fail. Rebuild this component once the provider exists.
                print(f"  ! LIBRARY {lib}: provider {rom} not built (its imports -> stubs)")
                STUBBED_LIBS.append(stem)
                continue
        else:
            print(f"  ! LIBRARY {lib}: no provider registered (its imports -> stubs)")
            STUBBED_LIBS.append(stem)
            continue
        if not defp:
            print(f"  ! LIBRARY {lib}: no .def found")
            continue
        order.append((stem, rom, defp, side))
    resolve, sidecars = {}, {}
    for stem, rom, defp, side in sorted(order, key=lambda t: t[0] == "euser"):
        d = parse_def(defp)
        for ordn, name in d.by_ordinal.items():
            if name not in d.absent:                # an ABSENT slot provides nothing
                resolve[x86_name(name)] = (rom, ordn)
        data_names.update(x86_name(n) for n in d.data_names)
        if stem == "euser":
            for i, n in enumerate(EUSER_EXTRA):
                resolve[n] = (rom, d.max_ordinal + 2 + i)
        sidecars[rom] = side
    # a `libs` entry naming another .def of a DLL the mmp already lists (cone2.lib beside cone.lib) must not
    # give that DLL a second import block
    return resolve, list(dict.fromkeys(rom for _, rom, _, _ in order)), data_names, sidecars


SF_ROOT = "/tmp/sflayout"


def sf_layout(comp, m) -> list[str]:
    """`sf_layout`: the component quotes a SIBLING package by a relative path written for the original
    source layout, sf/os/<package> (`#include "../../../../commsfw/..."` from networkingsrv). Mirror
    that layout: the component's own source dirs as REAL (empty) directories under SF_ROOT/os/<pkg>,
    every other oss.FCL.sf.os.* package as a symlink beside them, and each dir on -iquote -- so the
    `..` walk stays inside the mirror (a symlinked own dir would `..` back into baseline/)."""
    if not comp.get("sf_layout"):
        return []
    rel = os.path.relpath(m.path, MMP.BASE).replace("\\", "/")
    own = rel.split("/")[0]
    osroot = os.path.join(SF_ROOT, "os")
    os.makedirs(osroot, exist_ok=True)
    for pkg in os.listdir(MMP.BASE):
        if pkg.startswith("oss.FCL.sf.os.") and pkg != own:
            link = os.path.join(osroot, pkg[len("oss.FCL.sf.os."):])
            relink(os.path.join(MMP.BASE, pkg), link)
    out = []
    for d in sorted({os.path.dirname(s) for s in m.sources}):
        r = os.path.relpath(d, os.path.join(MMP.BASE, own))
        mirror = os.path.normpath(os.path.join(osroot, own[len("oss.FCL.sf.os."):], r))
        os.makedirs(mirror, exist_ok=True)
        out += ["-iquote", mirror]
    return out


def build(key: str) -> int:
    comp = C.COMPONENTS[key]
    m = MMP.parse(os.path.join(MMP.BASE, mmp_of(comp)), MMP_DEFS)
    rom = C.rom_name(key, m.targettype)
    work = os.path.join(WORK_ROOT, key)
    os.makedirs(work, exist_ok=True)
    os.makedirs(IMG_OUT, exist_ok=True)
    print(f"=== {key}: {m.target} ({m.targettype}) -> {rom}   [{len(m.sources)} sources]")

    incs = [x for p in m.userinc for x in ("-iquote", lp64_dir(p))] + sf_layout(comp, m)
    noinc = comp.get("noinc", [])
    user_sys = [f"-I{lp64_dir(p)}" for p in m.userinc + m.sysinc
                if not any(n in p.replace("\\", "/").lower() for n in noinc)]
    kind = "-D__EXE__" if m.is_exe else "-D__DLL__"
    # X32_DEFS="<key>:<MACRO>[,<key>:<MACRO>...]" -- opt-in diagnostic builds without a registry edit,
    # e.g. X32_DEFS=centralrepositorysrv:CENTREP_TRACE names every repository the server opens
    env_defs = [d.split(":", 1)[1] for d in os.environ.get("X32_DEFS", "").split(",")
                if ":" in d and d.split(":", 1)[0] == key]
    # X32_INCLUDE="<key>:<repo-relative header>[,...]" -- the same, force-included (-include) after the variant
    # header, e.g. X32_INCLUDE=mpmserver:toolchain/shims/mpm_rdebug/mpmlogger_rdebug.h = MPM's log on serial
    env_incs = [x for d in os.environ.get("X32_INCLUDE", "").split(",")
                if ":" in d and d.split(":", 1)[0] == key
                for x in ("-include", pathres(d.split(":", 1)[1]))]
    # incs_first: board copies of headers that must win over the mmp's own SYSTEMINCLUDE dirs (the STLport
    # compiler configuration, components.STLPORT_X32) -- searched before everything else
    # (-iquote too: a quoted #include searches the mmp's USERINCLUDE -iquote dirs before any -I -- Open C's "sysif.h")
    # Every STL user takes the board's STLport configuration and symcpp.h (components.STLPORT_X32): an mmp that has
    # STLport on its include path and no incs_first of its own gets them here (the gallery and alf widgets had neither)
    stl = not comp.get("incs_first") and any("stdapis/stlport" in p.replace("\\", "/").lower() for p in m.sysinc + m.userinc)
    first = [x for p in (comp.get("incs_first") or (C.STLPORT_X32 if stl else []))
             for x in (f"-iquote{lp64_dir(pathres(p))}", f"-I{lp64_dir(pathres(p))}")]
    flags = (BASE_FLAGS + BASE_DEFS + [kind] + [f"-D{x}" for x in m.macros + comp.get("defs", []) + env_defs]
             + first + incs + BASE_INCS + user_sys
             # the variant .hrh BEFORE e32def.h (abld's order): it defines __LEAVE_EQUALS_THROW__,
             # which e32def.h then drops because we build without C++ exceptions
             + ["-include", MMP.variant_for(m.path)] + PRE + env_incs
             + portable_flags(comp.get("flags", []))
             + comp.get("x32_flags", []) + (C.STLPORT_X32_FLAGS if stl else [])
             # `lp64_flags`: the 64-bit builds only (arm64, x64) -- e.g. the Open C headers for an ARM board component the
             # 32-bit ARM build compiles with the compiler's own <stdint.h>, which the 64-bit builds do not read
             + (comp.get("lp64_flags", []) if LP64 else []))
    # PHOREPOC_QT48=1: components_s4 copies x32_flags into flags too (ARM shares them) -> a repeated "-include X" pair; unguarded headers
    # (symcpp.h: std::nothrow_t) then redefine. Keep the first of each force-include.
    _seen, _dedup, _i = set(), [], 0
    while _i < len(flags):
        if flags[_i] == "-include" and _i + 1 < len(flags):
            if flags[_i + 1] not in _seen:
                _seen.add(flags[_i + 1])
                _dedup += flags[_i:_i + 2]
            _i += 2
            continue
        _dedup.append(flags[_i])
        _i += 1
    flags = _dedup
    if LP64:                            # every include dir and force-included file through the LP64 views
        flags = lp64_flags_view(flags)
    rt_flags = BASE_FLAGS + BASE_DEFS + [kind] + BASE_INCS + PRE
    # one needs a typeinfo slot in its vtable -> on for the mw/app layers + opt-in (`rtti`). The
    # runtime is the x32 libsupc++ () + toolchain/dll_rt/rtti_rt.cpp (its strcmp).
    # ehdll: a DLL whose own code throws / catches (component option eh=True): compiled with exceptions, linked with
    # x32_dll_eh.ld (keeps .eh_frame + the LSDAs), and its frames are registered with pheeh.dll (the process's one unwinder)
    # when it attaches. Needs typeinfo that carries the real vptr, so rtti is forced on.
    # (arm64: cxx_eh -- the 32-bit ARM build's option for a DLL whose own code throws and catches, the Alf widgets
    # and Photos -- takes this same path; x86 keeps eh= only)
    ehcode = bool(comp.get("eh") or (LP64 and A["cpu"] != "-D__CPU_X86" and comp.get("cxx_eh")))
    ehdll = ehcode and not m.is_exe
    # (LP64: an EXE that throws compiles the same way -- nothing registers frames there, the unwinder finds every
    # image's .eh_frame_hdr through its P64 exception descriptor; x32 EXEs keep their own route)
    if LP64 and ehcode:
        ehdll = True
    rtti = comp.get("rtti", MMP.variant_for(m.path) == MMP.S60_VARIANT_HRH) or ehdll
    if ehdll:
        flags = [f for f in flags if f != "-fno-exceptions"] + ["-fexceptions"]
        # (the board's GCCE-style placement new, as the ARM eh builds: with exceptions on it must say throw ())
        # (first of the force-includes: symcpp.h declares the operators with __NO_THROW, and port_prelude.h only defines it if unset)
        flags = ["-include", os.path.join(OS_ROOT, "toolchain/shims/stdcpp_board/gcce_nothrow.h")] + flags
        flags = flags + ["-DPH_EH_NEW=1"]       # (core's stlport_board/stl/_new.h)
    if rtti:
        flags = [f for f in flags if f != "-fno-rtti"] + ["-frtti"]

    real = comp.get("x32_real")
    drop = {d.lower() for d in ([] if real else comp.get("drop", [])) + comp.get("x32_drop", [])}
    srcs = [] if comp.get("nosrc") and not real else [s for s in m.sources if os.path.basename(s).lower() not in drop]
    srcs += [pathres(e) for e in comp.get("x32_extra", [] if real else comp.get("extra", []))]
    # the TStringTable + its _STLIT8s) + x.h. Missing until now, so e.g. XMLEntityReferences::Table
    # linked to xmlparser's unimpl stub and RStringPool::OpenL walked code bytes (mcsmenuserver).
    # The .h is generated next to the .cpp and put on the include path; epoc32/include is not touched.
    for st in m.stringtables:
        gen = os.path.join(work, "stringtable")
        os.makedirs(gen, exist_ok=True)
        local = os.path.join(gen, os.path.basename(st))
        stem = os.path.join(gen, os.path.splitext(os.path.basename(st))[0].lower())
        if not os.path.isfile(stem + ".cpp") or os.path.getmtime(stem + ".cpp") < os.path.getmtime(st):
            shutil.copyfile(st, local)
            r = subprocess.run(["perl", STRINGTABLE_PL, "./" + os.path.basename(local)], cwd=gen,
                               capture_output=True, text=True)
            if r.returncode or not os.path.isfile(stem + ".cpp"):
                print(f"  STRINGTABLE FAIL {os.path.basename(st)}: {(r.stdout + r.stderr).strip()[-300:]}")
                return 1
        srcs.append(stem + ".cpp")
        flags = flags + [f"-I{gen}"]
    srcs = [lp64_source(s) for s in srcs]
    arm_only = [s for s in srcs if s.lower().endswith(".cia")]
    if arm_only:
        print("  ! ARM naked-asm sources need an x32 replacement (x32_drop/x32_extra): "
              + ", ".join(os.path.basename(s) for s in arm_only))
        return 1

    uid2 = m.uids[0] if m.uids else 0
    uid3 = m.uids[1] if len(m.uids) > 1 else 0
    if m.targettype == "fsy" and not uid2:
        uid2 = 0x100039DF       # KFileSystemUidValue: the loader's REQ-UID check (abld's fsy rule)
    rt = [(os.path.join(XU, "xu_image.cpp"), []), (os.path.join(XU, "xu_cxxrt.cpp"), [])]
    # the image's own operator new/delete -- unless the component defines (and exports) its own: own_new
    # (Open C++'s libstdcpp.dll routes the global new/delete through its allocator)
    if not comp.get("own_new"):
        rt += [(os.path.join(EKA, "common", "gcchelp.cpp"), [])]
    if I686:
        # the 2010 IA-32 entry points (euser/epoc/x86 uc_exe.cia / uc_dll.cia: the 16-byte entry header, thread and
        # exception entry in cdecl asm) with their C++ halves
        cia = ["-x", "c++", "-D__CIA__"]
        x86 = os.path.join(EKA, "euser", "epoc", "x86")
        if m.is_exe:
            entry_src = (os.path.join(x86, "uc_exe.cia"), cia)
            rt += [(os.path.join(x86, "uc_exe.cpp"), [])]
        else:
            entry_src = (os.path.join(x86, "uc_dll.cia"), cia)
            rt += [(os.path.join(x86, "uc_dll.cpp"), ["-D__NO_ALLOC_DECLARATIONS__"] if comp.get("own_new") else []),   # (nwdl.h new/delete: own_new has its own)
                   (os.path.join(EKA, "euser", "epoc", "up_dll_tls.cpp"), []),    # Dll::Tls/SetTls/FreeTls (edllstub.lib)
                   (os.path.join(EKA, "euser", "epoc", "up_dll_file.cpp"), [])]
    elif m.is_exe:
        # own_entry: the start-up code that is wholly Phorepoc's, for a ported program whose licence takes no EPL-only code (GPL-2.0-only)
        entry_src = (os.path.join(XU, "xu_exe_own.cpp" if comp.get("own_entry") else "xu_exe.cpp"), [])
    else:
        entry_src = (os.path.join(XU, "xu_dll_own.cpp" if comp.get("own_entry") else "xu_dll.cpp"), [f"-DDLL_UID3=0x{uid3:08x}"] + (["-DPH_DLL_EH=1"] if ehdll else []))
        rt += [] if comp.get("own_entry") else [(os.path.join(EKA, "euser", "epoc", "up_dll_tls.cpp"), []),
               (os.path.join(EKA, "euser", "epoc", "up_dll_file.cpp"), [])]
    if rtti:
        rt += [(os.path.join(OS_ROOT, "toolchain", "dll_rt", "rtti_rt.cpp"), [])]
    if LP64:                            # the 64-bit runtime objects instead (lp64link.runtime)
        import lp64link
        entry_src, rt = lp64link.runtime(sys.modules[__name__], m, comp)

    jobs, objs = [], []
    for i, s in enumerate(srcs):
        obj = os.path.join(work, f"{i:03d}_{os.path.basename(s)}.o")
        extra = []
        if comp.get("cdriver") and s.lower().endswith(".c"):
            # called `std`), without the C++-only switches; C has no built-in wchar_t and the prefix
            # header typedefs __TText from it (cstdlib's stddef.h typedef switched off to match)
            # (`c_std`: another C dialect for the component's C sources, e.g. FFmpeg's C11)
            cstd = "-std=" + comp.get("c_std", "gnu99")
            cflags = [(cstd if f == "-std=gnu++03" else f) for f in flags
                      if f not in ("-frtti", "-fno-rtti", "-fno-access-control", "-fno-threadsafe-statics",
                                   "-fpermissive", "-fno-exceptions")]
            jobs.append((s, obj, ["-x", "c"] + cflags + ["-Dwchar_t=unsigned short", "-D__wchar_t_defined"]))
            objs.append(obj)
            continue
        # GCC knows .cpp/.CPP/.cc/.cxx/.C; any other spelling (contacts: CCntSession.Cpp) is taken as
        # LINKER INPUT -- nothing compiled, exit 0, and the link then misses the object 
        if s.endswith(".C") or os.path.splitext(s)[1] not in (".cpp", ".CPP", ".cc", ".cxx", ".c", ".c++", ".cp"):
            extra = ["-x", "c++"]
        jobs.append((s, obj, extra + flags))
        objs.append(obj)
    entry_o = os.path.join(work, "rt_entry.o")
    jobs.append((entry_src[0], entry_o, rt_flags + entry_src[1]))
    rt_objs = []
    for s, extra in rt:
        o = os.path.join(work, "rt_" + os.path.basename(s) + ".o")
        jobs.append((s, o, rt_flags + extra))
        rt_objs.append(o)
    if m.targettype == "lib":           # a static library: its own objects only, no entry/runtime
        jobs = jobs[:len(objs)]
    # `x32_sys_archives`: toolchain archives (by file name, found with gcc -print-file-name) linked into this component. With
    # eh they are copied with .eh_frame renamed like the objects (pheeh.dll: libgcc_eh.a, libsupc++.a)
    # (LP64: the exception runtime's libgcc_eh.a / libsupc++.a are built from the compiler's GCC source in the images'
    # large code model, once per build tree -- the distribution's are small-model, see tools/toolchain/build_ehrt_lp64.sh;
    # any other archive is the architecture compiler's own)
    sys_archives = []
    for an in comp.get("x32_sys_archives", []):
        if (LP64 or I686) and an in ("libgcc_eh.a", "libsupc++.a"):    # i686: the distribution's are PIC + stack-protected
            ehrt = os.path.join(BUILD, "ehrt-" + ARCH)
            if not all(os.path.isfile(os.path.join(ehrt, a)) for a in ("libgcc_eh.a", "libsupc++.a")):
                r = run(["bash", os.path.join(HERE, "..", "toolchain", "build_ehrt_lp64.sh"), ARCH, ehrt])
                print("  " + (r.stdout.strip().splitlines() or ["build_ehrt_lp64: no output"])[-1])
                if r.returncode:
                    print(r.stderr[-2000:])
                    return 1
            src_a = os.path.join(ehrt, an)
        else:
            cc_a = ([CC] + (["-m64"] if A["cpu"] == "-D__CPU_X86" else [])) if LP64 else ["gcc", *AS_MACHINE]
            src_a = run(cc_a + [f"-print-file-name={an}"]).stdout.strip()
        dst_a = os.path.join(work, "sys_" + an)
        shutil.copyfile(src_a, dst_a)
        if ehdll and EH_RENAME_ON:
            run(["objcopy", "--rename-section", EH_RENAME, dst_a])
        sys_archives.append(dst_a)
    failed = []
    with cf.ThreadPoolExecutor(JOBS) as ex:
        for src, rc, out in ex.map(lambda j: compile_one(*j), jobs):
            if rc:
                failed.append((src, out))
    if failed:
        seen = {}
        for src, out in failed:
            errs = [l for l in out.splitlines() if "error" in l.lower() or "fatal" in l.lower()][:4] or out.strip().splitlines()[-2:]
            seen.setdefault("|".join(e.split(": ", 1)[-1] for e in errs[:1]), []).append((src, errs))
        for _sig, group in seen.items():
            src, errs = group[0]
            more = f"  (+{len(group) - 1} more TUs, same first error)" if len(group) > 1 else ""
            print(f"  COMPILE FAIL {os.path.relpath(src, BUILD)}{more}")
            for l in errs:
                print("      " + l[-220:])
        print(f"  {len(failed)}/{len(jobs)} TUs failed")
        if os.environ.get("X32_FULLERR"):
            # X32_FULLERR=1: the first failure's whole compiler output (include chains, notes)
            print(failed[0][1][:6000])
        return 1
    if COMPILE_ONLY:                    # --compile-only (a CI shard): the objects only; a later pass links in provider order
        return 0
    if ehdll and EH_RENAME_ON:
        for o in [entry_o] + objs + rt_objs:
            r = run(["objcopy", "--rename-section", EH_RENAME, o])
            if r.returncode:
                print(r.stderr[-1000:])
                return 1
    if m.targettype == "lib":
        # STATICLIBRARY: an ar archive the consumers' link pulls members from (static_archive())
        a = static_archive(key)
        if os.path.exists(a):
            os.remove(a)
        r = run([A["prefix"] + "ar", "rcs", a, *objs])
        if r.returncode:
            print(r.stderr[-2000:])
            return 1
        print(f"  wrote {os.path.relpath(a, BUILD)} ({len(objs)} objects)")
        return 0
    # the mmp's STATICLIBRARY list: registered `lib` components, built first (closure())
    archives = []
    for sl in m.staticlibs:
        if sl.lower() == "edllstub.lib":    # built in: the runtime links the real Dll::Tls/FileName (header)
            continue
        _sn = sl.rsplit(".", 1)[0]
        a = static_archive(LIB_ALIASES.get(_sn.lower(), _sn) if os.environ.get("PHOREPOC_QT48") == "1" else _sn)   # qtmain -> qt48_main
        if not os.path.exists(a):
            print(f"  LINK FAIL STATICLIBRARY {sl}: {os.path.relpath(a, BUILD)} not built")
            return 1
        archives.append(a)
    # `x32_archives`: PREBUILT ar archives (repo-relative), linked like STATICLIBRARYs,
    # built outside the registry. A 64-bit build takes `<arch>_archives` (arm64_archives, x64_archives) when the entry
    # has one: a prebuilt library is built per architecture, and its set can differ (Mesa: the phone's or the VM's GPU driver)
    for a in comp.get(f"{ARCH}_archives", comp.get("x32_archives", [])) if LP64 else comp.get("x32_archives", []):
        a = pathres(a)
        if not os.path.exists(a):
            # a prebuilt archive a layer's prepare recipe makes: without it the component cannot be what the registry says
            print(f"  LINK FAIL x32_archives: {os.path.relpath(a, BUILD)} not built")
            return 1
        archives.append(a)

    if LP64:                            # the 64-bit back end: link -shared against the providers' ELFs, a 64-bit image
        import lp64link
        return lp64link.link(sys.modules[__name__], key, comp, m, rom, work, objs, archives, uid2, uid3, flags, rt_flags,
                             ehdll, sys_archives)

    # --- exports ------------------------------------------------------------------------------
    defp = (MMP.nocase(os.path.join(MMP.BASE, comp["def"])) or os.path.join(MMP.BASE, comp["def"])) if "def" in comp else m.def_path()
    if m.targettype == "plugin" and "def" not in comp and not m.deffile:
        defp = None
    defmap = parse_def(defp) if defp else None
    if m.targettype == "plugin" and not defmap:
        defmap = DefMap({1: "_Z24ImplementationGroupProxyRi"}, 1)
    if m.targettype == "ani" and not defmap:
        defmap = DefMap({1: "_Z15CreateCAnimDllLv"}, 1)
    if m.targettype == "fsy" and not defmap:
        # a file-system plug-in: no .def; EFILE does Lookup(1) -> CreateFileSystem (extern "C")
        defmap = DefMap({1: "CreateFileSystem"}, 1)
    if not m.is_exe and not defmap:
        if not objs and not archives:      # a registry entry with no sources and no .def (ssmcmdlists, foldersuite): nothing to link
            print("  ! no sources and no .def: nothing to link (skipped)")
            return 0
        print("  ! no .def found -- DLL would export nothing")
        return 1
    all_objs = objs + rt_objs
    archives = archives + sys_archives
    # a STATICLIBRARY can define exports too (ImageConversion.mmp: CImageProcessorExtension lives in
    # imageprocessorperf.lib): counting them makes them `-u` roots, which pulls the members in 
    defined = nm("--defined-only", entry_o, *all_objs, *archives)
    served = {}
    if defmap:
        for o, n in defmap.by_ordinal.items():
            xn = x86_name(n)
            if xn in defined:
                served[o] = xn
            elif n in defined:
                served[o] = n
    entry = "_E32Startup" if m.is_exe else "_E32Dll"
    roots = sorted(set(served.values())) + [STUB, entry]
    ld = os.path.join(HERE, ("x32_exe_eh.ld" if comp.get("eh") else "x32_exe.ld") if m.is_exe
                      else "x32_dll_eh.ld" if ehdll else "x32_dll.ld")

    def link(extra_objs, out, ignore):
        rsp = os.path.join(work, "link.rsp")
        with open(rsp, "w") as fh:
            fh.write("\n".join(f"-u {n}" for n in roots) + "\n")
            # archives as a group: armlink rescans every library until nothing new resolves, GNU ld
            # scans each once in order -- WebCore's 15 STATICLIBRARYs reference each other in cycles
            grp = ["--start-group"] + archives + ["--end-group"] if len(archives) > 1 else archives
            fh.write("\n".join([entry_o] + all_objs + extra_objs + grp + ([SUPCXX] if rtti and not ehdll else []) +
                               (I686_LIBGCC if I686 else [])) + "\n")
        # 260 MB of archives in seconds). X32_LD=bfd forces GNU ld.
        # `link_wrap` (registry): ld --wrap=<name>, as on ARM -- phgl puts the GL implementation's allocators on one heap
        args = [LD, "-m", LD_EMUL, "-n", "-q", "--gc-sections", "--no-demangle",
                *[f"--wrap={n}" for n in comp.get("link_wrap", [])],
                "-T", ld, f"@{rsp}", "-o", out]
        if ignore:
            args.insert(1, "--unresolved-symbols=ignore-all")
        r = run(args)
        if r.returncode:
            print(r.stderr[-3000:])
            raise SystemExit(f"{key}: link failed")

    t_phase = [time.monotonic()]
    def phase(label):
        now = time.monotonic()
        t_phase.append(now)
        times.append((label, now - t_phase[-2]))
    times = []
    elf1 = os.path.join(work, key + ".pass1.elf")
    link([], elf1, True)
    phase("ld pass 1")
    missing = sorted(nm("--undefined-only", elf1) - {""})
    phase("nm")
    # euser is always a provider: a few tiny mmps (lookuptable, the stub rasterizer) omit euser.lib
    # and would otherwise stub User::Panic
    libs = comp.get("libs", []) + m.libs + env_libs(key)
    if ehdll and key != "pheeh":        # the process's one unwinder and exception runtime (os/src/pheeh)
        libs = libs + ["pheeh.lib"]
    if not any(l.lower().startswith("euser.") for l in libs):
        libs = libs + ["euser.lib"]
    resolve, dll_order, data_names, sidecars = provider_maps(libs)
    # The runtime names the toolchain's archives reference (xu_rtnames.cpp): when no provider exports one, the image
    # carries the real function instead of a link stub. The link is repeated with that object (it imports User::Panic).
    rtn = sorted({RT_NAMES[n] for n in missing if n in RT_NAMES and n not in resolve})
    if rtn:
        rt_o = os.path.join(work, "rt_names_" + "_".join(rtn) + ".o")
        _s, rc, out = compile_one(os.path.join(XU, "xu_rtnames.cpp"), rt_o, rt_flags + [f"-DRT_{d}" for d in rtn])
        if rc:
            print(out[-800:])
            raise SystemExit(f"{key}: xu_rtnames.cpp failed")
        all_objs = all_objs + [rt_o]
        link([], elf1, True)
        missing = sorted(nm("--undefined-only", elf1) - {""})
    imports = {n: resolve[n] for n in missing if n in resolve and resolve[n][0] != rom}
    # A typeinfo a provider really exports (euser's 44 _ZTI*: CBase, CActive ... compiled -frtti, base chains intact) is
    # IMPORTED like any other data symbol, so a throw / catch / dynamic_cast in this image meets the one real object.
    # Only a typeinfo nobody exports gets the synthesized leaf below. _ZTS (the name string) is never imported.
    def _provider_stubs_it(n):          # its provider's export table serves this ordinal with the unimpl stub (or lacks it)
        side = sidecars.get(imports[n][0])
        if not side or not os.path.exists(side):
            return True
        sm = json.load(open(side))
        ent = sm["ordinals"].get(str(imports[n][1]))
        return ent is None or ent[1] == sm["stub_offset"]
    for n in [n for n in missing if n.startswith("_ZTI") and n in imports and _provider_stubs_it(n)]:
        del imports[n]
    ti_names = [n for n in missing if n.startswith("_ZTI") and n not in imports]
    for n in missing:
        if n.startswith("_ZTS"):
            imports.pop(n, None)
    stub_names = [n for n in missing if n not in imports and not n.startswith(("_ZTI", "_ZTS"))]
    # an exception-handling DLL takes its RTTI runtime from pheeh.dll (it links no libsupc++): a synthesized leaf typeinfo
    # (below) needs __class_type_info's vtable even when none of the image's own objects referenced it
    _ctvt = "_ZTVN10__cxxabiv117__class_type_infoE"
    if ti_names and rtti and ehdll and _ctvt not in imports and _ctvt in resolve and resolve[_ctvt][0] != rom:
        imports[_ctvt] = resolve[_ctvt]
    data_imps = {n: imports.pop(n) for n in list(imports)
                 if n in data_names or n.startswith(("_ZTV", "_ZTI", "_ZTS"))}

    veneer_s = devlink.make_veneers_x32(work, imports.keys(), key, I686)
    veneer_o = veneer_s + ".o"
    stub_s = os.path.join(work, "unimpl_stubs.s")
    with open(stub_s, "w", newline="\n") as fh:
        for n in stub_names:
            fh.write(f'\t.section .text.unimpl.{n},"ax",@progbits\n\t.globl {n}\n'
                     f"\t.type {n},@function\n{n}:\n\tjmp {STUB}\n")
        for n in data_imps:         # link-time placeholder; the site IS the import slot
            fh.write(f'\t.section .rodata.dimp.{n},"a",@progbits\n\t.balign 4\n\t.globl {n}\n{n}:\n\t.long 0\n')
        if ti_names:
            # A leaf __class_type_info (vptr, name): our providers are mostly -fno-rtti, so the
            # real typeinfo does not exist. libsupc++ compares typeinfos by NAME, so a leaf with
            # the right name matches; the vptr has to be real, though -- dynamic_cast walks the
            # bases through it (a null one = KERN-EXEC 3 at 0x1c, Phonebook2's CAknViewAppUi).
            vptr = "_ZTVN10__cxxabiv117__class_type_infoE+8" if rtti else "0"
            fh.write('\t.section .rodata.synth_typeinfo,"a",@progbits\n\t.balign 4\n')
            for n in ti_names:
                fh.write(f"\t.globl {n}\n{n}:\n\t.long {vptr}\n\t.long 1f\n1:\t.asciz \"{n[4:]}\"\n\t.balign 4\n")
        fh.write('\t.section .note.GNU-stack,"",@progbits\n')
    stub_o = stub_s + ".o"
    for s, o in ((veneer_s, veneer_o), (stub_s, stub_o)):
        r = run(["gcc", *AS_MACHINE, "-c", s, "-o", o])
        if r.returncode:
            print(r.stderr[-2000:])
            return 1

    elf2 = os.path.join(work, key + ".elf")
    phase("veneers/stubs")
    link([veneer_o, stub_o], elf2, False)
    phase("ld pass 2")
    with open(elf2, "rb") as fh:
        ext = elf.extract(fh.read(), data_imports=frozenset(data_imps))
    phase("elf extract")
    if entry not in ext.symbols:
        raise SystemExit(f"{key}: entry {entry} missing")
    if not m.is_exe and (ext.data or ext.bss_size) and not (comp.get("allow_wsd") or m.allowdlldata or ehdll):
        print(f"  ! DLL has writable static data: data={len(ext.data)} bss={ext.bss_size}")
        syms = run(["nm", "-S", "--size-sort", "-C", elf2]).stdout.splitlines()
        for l in [l for l in syms if l.split()[2:3] and l.split()[2] in "bBdD"][-8:]:
            print("      " + l)
        return 1

    stub_off = ext.symbols[STUB] - ext.code_base
    export_offsets, real, unimpl_ords = [], 0, []
    if defmap:
        for ordn in range(1, defmap.max_ordinal + 1):
            n = served.get(ordn)
            if n and n in ext.symbols:
                export_offsets.append(ext.symbols[n] - ext.code_base)
                real += 1
            else:
                export_offsets.append(stub_off)
                dn = defmap.name(ordn)
                if dn:
                    unimpl_ords.append(("ABSENT" if dn in defmap.absent else "GAP", ordn, dn))
    if not comp.get("def_gaps") and own_def_gaps(defp, unimpl_ords):       # def_gaps=True: empty here on purpose
        raise SystemExit(f"{key}: " + own_def_gaps(defp, unimpl_ords))
    import_list = devlink.import_blocks(ext, imports, dll_order=dll_order, arch="x32")
    if data_imps:
        blocks = {d: list(e) for d, e in import_list}
        for n, (dll, ordn) in data_imps.items():
            for off, addend in ext.data_import_sites.get(n, []):
                sa = addend - 0x100000000 if addend >= 0x80000000 else addend
                if not -0x8000 <= sa <= 0x7FFF:
                    raise SystemExit(f"{key}: DATA import {n} addend {sa} outside a signed 16-bit field")
                # a NEGATIVE addend (Qt: &QVectorData::shared_null - 8) is two's complement in the slot's upper half:
                # rombuild sign-extends it; the F32 loader (RAM-loaded images) would not -- none such yet
                blocks.setdefault(dll, []).append((off, ordn, sa & 0xFFFF))
        import_list = [(d, sorted(blocks[d])) for d in dll_order if d in blocks]
    # %rip-relative references to imported statics: the ROM prelinker aims them (the .pcrel sidecar's pcimp lines). A RAM-loaded
    # (`sis`) image has no prelinker: these go in the import table like the others, flagged PC-RELATIVE by bit 15 of the ordinal
    # field (the F32 loader's svElfDerivedFixupImportAddresses: location := export + addend - location's run address)
    if comp.get("sis"):
        blocks = {d: list(e) for d, e in import_list}
        for n, (dll, ordn) in data_imps.items():
            for off, addend in ext.data_import_pcrel.get(n, []):
                sa = addend - 0x100000000 if addend >= 0x80000000 else addend
                if not -0x8000 <= sa <= 0x7FFF or ordn >= 0x8000:
                    raise SystemExit(f"{key}: PC-relative DATA import {n} ({ordn}, addend {sa}) does not fit the 16+15 bit fields")
                blocks.setdefault(dll, []).append((off, ordn | 0x8000, sa & 0xFFFF))
        import_list = [(d, sorted(blocks[d])) for d in dll_order if d in blocks]
        ext.pcimp = []
    else:
        ext.pcimp = [(dll, ordn, off, addend) for n, (dll, ordn) in data_imps.items()
                     for off, addend in ext.data_import_pcrel.get(n, [])]
    import_list = [(d, e) for d, e in import_list if e]
    n_imp = sum(len(e) for _, e in import_list)

    # imports that bind an ordinal its provider serves with its unimpl stub = EUSRNIMP at run time
    on_stub = []
    for n, (dll, ordn) in list(imports.items()) + list(data_imps.items()):
        side = sidecars.get(dll)
        if not side or not os.path.exists(side):
            continue
        sm = json.load(open(side))
        ent = sm["ordinals"].get(str(ordn))
        if ent is None or ent[1] == sm["stub_offset"]:
            if n in ext.symbols or n in data_imps:
                on_stub.append(f"{n} @ {dll} {ordn}")

    print(f"  code {len(ext.code)} B  data {len(ext.data)}  bss {ext.bss_size}   "
          f"exports {real}/{defmap.max_ordinal if defmap else 0} real   imports {n_imp} ("
          + ", ".join(f"{d} {len(e)}" for d, e in import_list) + f")   {len(stub_names)} link stubs"
          f"   {len(on_stub)} imports on a provider stub")
    if stub_names:
        dm = run(["c++filt"], input="\n".join(stub_names[:None if os.environ.get("X32_ALL_STUBS") else 15])).stdout.splitlines()
        for l in dm:
            print("      stub: " + l)
    if on_stub:
        dm = run(["c++filt"], input="\n".join(on_stub[:15])).stdout.splitlines()
        for l in dm:
            print("      on provider stub: " + l)

    kw = {}
    if m.is_exe:
        # EPOCSTACKSIZE was sized for RVCT Thumb frames; x86-64 frames are bigger (Logs: 0x2710 declared,
        # overflowed in AknLayoutUtils, ). Twice the declared size, the default as a floor, 80 KB cap.
        stack = comp.get("stack") or min(max(2 * (m.stack or 0), DEFAULT_STACK), 0x14000)
        # heap_max: the software OpenVG  rasterises vector icons inside the calling thread's heap,
        # CSvgtFbsRasterizer::RenderMaskL). A maximum only -- the heap still commits on demand -- so every
        # EXE gets at least 8 MB; `heap_max` in the registry overrides (wserv: 16 MB).
        kw = dict(exe=True, stack_size=stack,
                  heap_min=m.heap[0] or 0x1000,
                  heap_max=comp.get("heap_max") or max(m.heap[1] or 0x100000, 0x800000))
    # `sis` : an image that ships as a SIS is LOADED FROM RAM, where no prelinker re-aims its %rip->static
    # displacements (the .pcrel sidecar) -- they go into the code relocations as KX32PcRelRelocType (0x4000), which
    # the board's F32 loader applies as += (data delta - code delta); rombuild skips them (the sidecar covers ROM).
    code_types = dict(ext.code_reloc_types)
    if comp.get("sis"):
        code_types.update({o: 0x4000 for o in ext.code_pcrel_data})
        # the REAL loader wants the export directory inside the code, each entry code-relocated
        kw["exports_in_code"] = True
    img = e32image.build_dll(
        ext.code, export_offsets, cpu=e32image.CPU_X86, uid2=uid2, uid3=uid3,
        entry_point=ext.symbols[entry] - ext.code_base, imports=import_list,
        code_relocs=sorted(code_types) if code_types else ext.code_relocs, code_reloc_types=code_types,
        code_base=ext.code_base, data=ext.data, data_base=ext.data_base,
        bss_size=ext.bss_size, data_relocs=ext.data_relocs,
        data_reloc_types=ext.data_reloc_types,
        # every image carries ALL capabilities (the bring-up default); `sis`  = the mmp's CAPABILITY: SWI
        # compares the file description's capabilities with the image's, and grants only user capabilities
        cap1=m.cap_bits() if comp.get("sis") else 0xFFFFFFFF,
        cap2=0 if comp.get("sis") else 0xFFFFFFFF, **kw)
    out = os.path.join(IMG_OUT, rom)
    with open(out, "wb") as fh:
        fh.write(img)
    e32image.write_pcrel_sidecar(out, ext)
    phase("image + sidecar")
    if t_phase[-1] - t_phase[0] > 30:
        print("  [time] " + ", ".join(f"{l} {d:.0f}s" for l, d in times))
    with open(out + ".exports.json", "w", newline="\n") as fh:
        json.dump({"code_base": ext.code_base, "stub_offset": stub_off, "uid3": uid3,
                   "count": len(export_offsets),
                   "ordinals": {str(o): [served.get(o), export_offsets[o - 1]]
                                for o in range(1, len(export_offsets) + 1)}}, fh, indent=0)
    with open(out + ".meta", "w") as fh:
        fh.write(f"stub=0x{ext.symbols[STUB]:X}")
    # the LIBRARYs whose imports became stubs (no provider yet) -- an image linked BEFORE its provider
    with open(out + ".stubs", "w", newline="\n") as fh:
        fh.write("\n".join(globals().get("STUBBED_LIBS", [])) + "\n")
    # sidecar for tools/stub_audit.py: every name this image calls that no provider exports (one per line)
    with open(out + ".linkstubs", "w", newline="\n") as fh:
        fh.write("".join(n + "\n" for n in sorted(stub_names)))
    # sidecar for tools/unimpl_exports.py: the .def ordinals this image serves with the unimplemented-export stub --
    # ABSENT (retired in the release the .def comes from: fine) or GAP (a real export nothing provides)
    with open(out + ".unimpl", "w", newline="\n") as fh:
        fh.write("".join(f"{k} {o} {n}\n" for k, o, n in unimpl_ords))
    if comp.get("sis"):
        # a SIS image is LOADED FROM RAM: the real F32 loader's checks must pass, or it answers KErrCorrupt
        from loadercheck import check_loader
        bad = check_loader(img)
        if bad:
            raise SystemExit(f"{key}: the real loader would refuse {rom}: " + "; ".join(bad))
    print(f"  wrote {os.path.relpath(out, BUILD)} ({len(img)} B)  "
          + ("[loader-checked]" if comp.get("sis") else ""))
    return 0


def static_archive(key: str) -> str:
    a = os.path.join(WORK_ROOT, key.lower(), key.lower() + ".a")
    # S^4 builds: an S^3 static library (P.I.P.S.'s libcrt0 ...) comes from the S^3 tree, as its images do
    if S4 and not os.path.exists(a) and key.lower() not in __import__("components_s4").COMPONENTS:
        s3 = os.path.join(BUILD, "mmp-x32", key.lower(), key.lower() + ".a")
        if os.path.exists(s3):
            return s3
    return a


def closure(roots: list[str]) -> list[str]:
    """The roots + every registry component they reach through LIBRARY (and `libs`) lists,
    providers first. BUILTIN modules have their own builders and are not part of it."""
    order, seen = [], set()

    def visit(k):
        if k in seen or k not in C.COMPONENTS:
            return
        seen.add(k)
        comp = C.COMPONENTS[k]
        try:
            m = MMP.parse(os.path.join(MMP.BASE, mmp_of(comp)), MMP_DEFS)
        except (Exception, SystemExit) as e:   # noqa: BLE001 -- one unreadable mmp must not stop the whole order:
            print(f"=== {k}: mmp unreadable, built last: {(str(e).splitlines() or ['?'])[0][:160]}")   # its build reports it
            order.append(k)
            return
        for lib in comp.get("libs", []) + m.libs + m.staticlibs + env_libs(k):
            visit(lib.rsplit(".", 1)[0].lower())
        order.append(k)
    for r in roots:
        visit(r)
    return order


COMPILE_ONLY = False
SHARD = None


def shard(keys):
    """--shard i/n: every n-th key from the i-th (a CI matrix job's share of a bulk build)."""
    if not SHARD:
        return keys
    i, n = SHARD
    mine = keys[i::n]
    print(f"shard {i}/{n}: {len(mine)} of {len(keys)} components")
    return mine


def build_key(k: str) -> int:
    """One component of a bulk build: its result (0 = built), every failure printed with a FAIL line."""
    if LP64 and k == "euser":       # euser has its own recipe (the runtime's euser.tus), as on x32
        import lp64link
        try:
            return lp64link.build_euser(sys.modules[__name__])
        except (SystemExit, Exception) as e:
            print(f"  FAILED: {str(e)[:1500]}")
            return 1
    if LP64 and k in lp64_base():   # hal, efsrv, efile: no registry entry (lp64link.BASE)
        try:
            return sys.modules["lp64link"].build_base(sys.modules[__name__], k)
        except (SystemExit, Exception) as e:
            print(f"  FAILED: {str(e)[:1500]}")
            return 1
    if k not in C.COMPONENTS:
        print(f"=== {k}: not in emitter/components.py")
        return 1
    try:
        r = build(k)
        if r:       # (a return path that printed no FAIL line: the CI guard names failed components by FAIL)
            print(f"  FAILED: {k} (exit {r})")
        return r
    except (SystemExit, Exception) as e:
        print(f"  FAILED: {str(e)[:1500]}")
        return 1


# LINK_JOBS (default 1 = one component at a time): a bulk build links this many components at once, each in its own
# process, level by level -- a component starts only when every registry component it links against has finished.
# Each component's output is printed in one piece when it ends.
LINK_JOBS = int(os.environ.get("LINK_JOBS", "1"))


def deps_of(k: str) -> list[str]:
    """The registry components k links against (closure()'s edges)."""
    comp = C.COMPONENTS.get(k)
    if comp is None:
        return []
    try:
        m = MMP.parse(os.path.join(MMP.BASE, mmp_of(comp)), MMP_DEFS)
    except (Exception, SystemExit):   # noqa: BLE001 -- unreadable: no edges, its build reports it
        return []
    return [lib.rsplit(".", 1)[0].lower() for lib in comp.get("libs", []) + m.libs + m.staticlibs + env_libs(k)]


def _build_captured(k: str):
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        r = build_key(k)
    return k, r, buf.getvalue()


def parallel_build(keys: list[str]) -> int:
    """keys (providers first) in LINK_JOBS worker processes, by dependency level."""
    import multiprocessing as mp
    inset = set(keys)
    level: dict[str, int] = {}
    for k in keys:              # providers come first, so a dependency's level is known (a cycle: treated as level 0)
        level[k] = 1 + max((level.get(d, -1) for d in deps_of(k) if d in inset and d != k), default=-1)
    levels = sorted(set(level.values()))
    print(f"parallel link: {len(keys)} components, {len(levels)} levels, {LINK_JOBS} at a time", flush=True)
    rc = 0
    with cf.ProcessPoolExecutor(LINK_JOBS, mp_context=mp.get_context("fork")) as ex:
        for lv in levels:
            batch = [k for k in keys if level[k] == lv]
            for k, r, out in ex.map(_build_captured, batch):
                sys.stdout.write(out)
                sys.stdout.flush()
                rc |= r
    return rc


def main() -> int:
    global COMPILE_ONLY, SHARD
    keys = sys.argv[1:]
    if "--compile-only" in keys:
        COMPILE_ONLY = True
        keys.remove("--compile-only")
    if "--shard" in keys:
        j = keys.index("--shard")
        i, n = keys[j + 1].split("/")
        SHARD = (int(i), int(n))
        del keys[j:j + 2]
    if not keys:
        print(__doc__)
        return 2
    if keys[0] == "--closure":          # build the roots' whole registry dependency closure
        keys = closure(keys[1:])
        print("closure: " + " ".join(keys))
    elif keys[0] == "--all":            # every registry component, providers first 
        # (arm_only: components only an ARM image carries -- the Photos and Alf widget stacks, the ARM SDK runtimes --
        # none for x86; arm64 builds them, except arm32_only: the runtime of 32-bit ARM EABI SDK apps, drtaeabi,
        # scppnwdl, stdnew, libstdcppv5, which no 64-bit image imports)
        arm64 = LP64 and A["cpu"] != "-D__CPU_X86"
        keys = closure([k for k, c in C.COMPONENTS.items()
                        if not (c.get("arm_only") and not arm64) and not (arm64 and c.get("arm32_only"))
                        and not c.get("package_only") and (not c.get("needs") or has_layer(c["needs"]))])
        print(f"all: {len(keys)} components")
        prune_gated(C.COMPONENTS, [IMG] + ([IMG_OUT] if S4 else []), keys)
        if LP64:                        # the 64-bit base first: euser, hal, efsrv, efile (lp64link.BASE_ORDER)
            import lp64link
            keys = lp64link.BASE_ORDER + [k for k in keys if k not in lp64link.BASE_ORDER]
    if keys[:1] == ["--list-closure"]:
        print(" ".join(closure(keys[1:])))
        return 0
    if keys[:1] == ["--list-closure-roms"]:     # the ROM file names, for tools/make_phorepoc_rom.sh
        print(" ".join(C.rom_name(k, MMP.parse(os.path.join(MMP.BASE, mmp_of(C.COMPONENTS[k])),
                                               MMP_DEFS).targettype) for k in closure(keys[1:])))
        return 0
    keys = shard(keys)
    rc = 0
    serial = keys
    if LINK_JOBS > 1 and not COMPILE_ONLY and len(keys) > 1:
        # the LP64 base (euser, hal, efsrv, efile) serially first; then every other component by dependency level
        serial = [k for k in keys if LP64 and (k == "euser" or k in lp64_base())]
    for k in serial:
        rc |= build_key(k)
    if serial is not keys:
        rc |= parallel_build([k for k in keys if k not in serial])
    if LP64 and not COMPILE_ONLY:       # what linked before a provider of its existed (x32: `phe component stale`)
        import lp64link
        me = sys.modules[__name__]

        def _again(k):
            r = lp64link.build_base(me, k) if k in lp64link.BASE else build(k)
            if r:
                print(f"=== {k}: relink\n  FAILED: {k} (relink exit {r})")
            return r
        rc |= lp64link.relink(me, _again)
    return rc


def lp64_base():
    import lp64link
    return lp64link.BASE


if __name__ == "__main__":
    raise SystemExit(main())

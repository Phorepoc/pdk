# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""lp64link -- the 64-bit (LP64) back end of build_mmp_x32.py (--arch x64 | arm64).

build_mmp_x32.py compiles a component exactly as for x32 (the same registry entry, .mmp, sources and code-generation
rules; its arch table supplies the compiler and machine options). This module does what differs after that:

  * runtime(): the objects linked into every image -- the arch's DLL / EXE entry point (core os/toolchain/<arch>, or the
    x86 family's x32/x64user on x64), the image's own operator new/delete (gcchelp.cpp) and, for a DLL, the real
    Dll::Tls / Dll::FileName (up_dll_tls.cpp, up_dll_file.cpp);
  * link(): an ET_DYN (-shared, lp64_init.ld) against the providers' ELFs, so every reference into another DLL is a
    dynamic relocation; p64image.py turns those into imports by ordinal. A LIBRARY with no provider built gets a stub
    per symbol (a call panics, as x32's link stubs);
  * the export list: the DLL's EABI .def order plus its frozen LP64 additions (lp64_def.py; the additions lists live
    in core os/toolchain/<arch>/defs/<component>.add);
  * build_euser(): euser.dll from the arch's source list (os/toolchain/<arch>/euser.tus).

Outputs, in BUILD/<arch>img: <rom> (the image), <rom>.elf (what importers link against), <rom>.lp64.def (its exports).
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess

import lp64_def
import p64image as P64

EUSER_UID3 = 0x100039E5
LF = ["-nostdlib", "-shared", "-Wl,-Bsymbolic", "-Wl,-z,noseparate-code", "-Wl,-z,max-page-size=4096",
      "-Wl,-z,norelro", "-Wl,-z,notext", "-Wl,--hash-style=sysv"]
# the C++ ABI type_info classes euser carries (built -frtti): one copy per process, exported like the rest of euser
SUPCXX_MEMBERS = ["dyncast.o", "tinfo.o", "tinfo2.o", "class_type_info.o", "si_class_type_info.o",
                  "vmi_class_type_info.o", "array_type_info.o", "enum_type_info.o", "function_type_info.o",
                  "fundamental_type_info.o", "pbase_type_info.o", "pmem_type_info.o", "pointer_type_info.o"]


def _run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", **kw)


def _x86(B) -> bool:
    return B.A["cpu"] == "-D__CPU_X86"


def _tool(B, name: str) -> str:
    return B.A["prefix"] + name


def _ld_flags(B) -> list[str]:
    return (["-m64"] if _x86(B) else []) + LF + ["-Wl,-T," + os.path.join(B.HERE, "lp64_init.ld")]


def runtime(B, m, comp, uid3: int = 0):
    """(entry source, [(source, extra flags)]) for one image."""
    rt = []
    if m.is_exe:
        entry = os.path.join(B.XU, "xu_exe.cpp") if _x86(B) else os.path.join(B.RUNTIME, "exe_entry.cpp")
        entry = (entry, [])
    else:
        uid3 = uid3 or (m.uids[1] if len(m.uids) > 1 else 0)
        entry = (os.path.join(B.XU, "xu_dll.cpp"), [f"-DDLL_UID3=0x{uid3:08x}"]) if _x86(B) else \
            (os.path.join(B.RUNTIME, "dll_entry.cpp"), [])
    if not comp.get("own_new"):
        rt.append((B.lp64_source(os.path.join(B.EKA, "common", "gcchelp.cpp")), []))
    if not m.is_exe:
        rt += [(B.lp64_source(os.path.join(B.EKA, "euser", "epoc", "up_dll_tls.cpp")), []),
               (B.lp64_source(os.path.join(B.EKA, "euser", "epoc", "up_dll_file.cpp")), [])]
    return entry, rt


def _syms(B, elf: str, mode: str) -> set[str]:
    out = _run([_tool(B, "nm"), "-D", mode, elf]).stdout
    names = set()
    for line in out.splitlines():
        p = line.split()
        if mode == "--defined-only":
            if len(p) == 3 and p[1] in "TWRDBVi":
                names.add(p[2])
        elif p:
            names.add(p[-1])
    return names


def _provider(B, stem: str):
    """(rom, elf, export list) of a LIBRARY entry, or None when it is not built for this architecture."""
    if stem == "euser":
        rom = "euser.dll"
    elif stem in B.C.COMPONENTS:
        mm = B.MMP.parse(os.path.join(B.MMP.BASE, B.mmp_of(B.C.COMPONENTS[stem])), B.MMP_DEFS)
        rom = B.C.rom_name(stem, mm.targettype)
    else:
        return None
    elf, lst = os.path.join(B.IMG, rom + ".elf"), os.path.join(B.IMG, rom + ".lp64.def")
    return (rom, elf, lst) if os.path.isfile(elf) and os.path.isfile(lst) else None


def _frozen(B, key: str) -> str:
    return os.path.join(B.RUNTIME, "defs", key.lower() + ".add")


def _exports(B, key, comp, m, defined: set[str], work: str) -> list[str]:
    if m.is_exe:
        return []
    defp = ((B.MMP.nocase(os.path.join(B.MMP.BASE, comp["def"])) or os.path.join(B.MMP.BASE, comp["def"]))
            if "def" in comp else m.def_path())
    if m.targettype == "plugin" and "def" not in comp and not m.deffile:
        return ["_Z24ImplementationGroupProxyRi"]           # ECOM: ordinal 1
    fixed = {"ani": "_Z15CreateCAnimDllLv", "fsy": "CreateFileSystem"}.get(m.targettype)
    if fixed and not (defp and os.path.isfile(defp)):
        return [fixed] + sorted(defined - {fixed})
    fz = _frozen(B, key)
    frozen = [l.strip() for l in open(fz) if l.strip()] if os.path.isfile(fz) else None
    names, extra = lp64_def.freeze(defp if defp and os.path.isfile(defp) else None, defined, frozen)
    with open(os.path.join(work, key + ".lp64.add"), "w", newline="\n") as fh:     # a grown list, to freeze in core
        fh.write("\n".join(extra) + "\n")
    return names


def _stub_object(B, work: str, names: list[str]) -> str:
    """A hidden local stub for every symbol no provider supplies: a call panics (User::Invariant)."""
    s = os.path.join(work, "lp64_stubs.s")
    jump = "jmp" if _x86(B) else "b"
    with open(s, "w", newline="\n") as fh:
        fh.write("\t.text\n")
        for n in names:
            fh.write(f"\t.globl {n}\n\t.hidden {n}\n\t.type {n},%function\n{n}:\n\t{jump} _ZN4User9InvariantEv\n")
        fh.write('\t.section .note.GNU-stack,"",%progbits\n')
    o = s + ".o"
    r = _run([B.CC] + (["-m64"] if _x86(B) else []) + ["-c", s, "-o", o])
    if r.returncode:
        raise SystemExit("stub object: " + r.stderr[-800:])
    return o


def _pack(B, key, comp, m, rom, elf, entry, exports, imports, uid2, uid3, work):
    kw = {}
    if m.is_exe:
        # the x32 rule: EPOCSTACKSIZE was sized for 32-bit frames; twice the declared size, a floor and a cap
        stack = comp.get("stack") or min(max(2 * (m.stack or 0), B.DEFAULT_STACK), 0x14000)
        kw = dict(heap=(m.heap[0] or 0x1000, comp.get("heap_max") or max(m.heap[1] or 0x100000, 0x800000)), stack=stack)
    img = P64.build(elf, exports, entry, m.is_exe, uid2=uid2, uid3=uid3, imports=imports, **kw)
    out = os.path.join(B.IMG_OUT, rom)
    with open(out, "wb") as fh:
        fh.write(img)
    shutil.copyfile(elf, out + ".elf")
    with open(out + ".lp64.def", "w", newline="\n") as fh:
        fh.write("\n".join(exports) + "\n")
    print(f"  wrote {os.path.relpath(out, B.BUILD)} ({len(img)} B, {sum(1 for e in exports if e != '-')} exports, "
          f"imports from {len(imports)} DLLs)")
    return 0


def link(B, key, comp, m, rom, work, objs, archives, uid2, uid3, flags, rt_flags, ehdll) -> int:
    entry_src, rt = runtime(B, m, comp, uid3)
    entry_o = os.path.join(work, "rt_entry.o")
    rt_objs = [os.path.join(work, "rt_" + os.path.basename(s) + ".o") for s, _ in rt]
    entry = "_E32Startup" if m.is_exe else "_E32Dll"
    libs = comp.get("libs", []) + m.libs + B.env_libs(key)
    if not any(l.lower().startswith("euser.") for l in libs):
        libs = libs + ["euser.lib"]
    stems = list(dict.fromkeys(B.LIB_ALIASES.get(l.rsplit(".", 1)[0].lower(), l.rsplit(".", 1)[0].lower()) for l in libs))
    provs, missing = [], []
    for st in stems:
        if st == key:
            continue
        p = _provider(B, st)
        (provs if p else missing).append(p or st)
    if missing:
        print(f"  ! LIBRARY {', '.join(missing)}: not built for {B.ARCH} (their imports -> stubs)")
    provided = {}
    for rom_p, _elf, lst in provs:
        for n in P64.read_def(lst):
            if n != "-":
                provided.setdefault(n, rom_p)
    elf = os.path.join(work, key + ".elf")
    gxx = _tool(B, "g++")
    base = [gxx, *_ld_flags(B), f"-Wl,-e,{entry}", f"-Wl,-u,{entry}"] + (["-Wl,--gc-sections"] if m.is_exe else [])
    grp = ["-Wl,--start-group", *archives, "-Wl,--end-group"] if archives else []
    inputs = [entry_o] + objs + rt_objs + grp + [e for _, e, _ in provs]

    def ld(extra):
        r = _run(base + inputs + extra + ["-lgcc", "-o", elf])
        if r.returncode:
            print(r.stderr[-3000:])
            raise SystemExit(f"{key}: link failed")
    ld([])
    und = sorted(_syms(B, elf, "--undefined-only") - set(provided) - {""})
    if und:
        print(f"  {len(und)} link stubs (no provider exports them)")
        ld([_stub_object(B, work, und)])
    defined = _syms(B, elf, "--defined-only")
    exports = _exports(B, key, comp, m, defined, work)
    by_dll = {}
    for rom_p, _elf, lst in provs:
        by_dll[rom_p] = P64.read_def(lst)
    imports = sorted(by_dll.items())
    return _pack(B, key, comp, m, rom, elf, entry, exports, imports, uid2, uid3, work)


def build_euser(B) -> int:
    """euser.dll for this architecture: the arch's source list (os/toolchain/<arch>/euser.tus), each source through
    the LP64 shims, the compiler's C++ ABI type_info classes, every global exported in euseru.def's order."""
    work = os.path.join(B.WORK_ROOT, "euser")
    os.makedirs(os.path.join(work, "supc"), exist_ok=True)
    os.makedirs(B.IMG_OUT, exist_ok=True)
    eu = os.path.join(B.EKA, "euser")
    srcs = []
    for line in open(os.path.join(B.RUNTIME, "euser.tus")):
        t = line.split("#")[0].strip()
        if not t:
            continue
        if t.startswith("@"):
            srcs.append(os.path.join(B.OS_ROOT, t[1:]))
        else:
            hits = sorted(glob.glob(os.path.join(eu, t)))
            if not hits:
                raise SystemExit(f"euser.tus: {t} matches nothing")
            srcs += [os.path.normpath(h) for h in hits]
    srcs = [B.lp64_source(s) for s in dict.fromkeys(srcs)]
    flags = ([f if f != "-fno-rtti" else "-frtti" for f in B.BASE_FLAGS] + B.BASE_DEFS
             + ["-D__DLL__", "-D__EXPORT_MEMCPY__", "-D__SMP__", "-DSYMBIAN_DISTINCT_LOCALE_MODEL"]
             + ["-I", eu, "-I", os.path.join(eu, "unicode"), "-I", os.path.join(eu, "epoc", "x86")]
             + B.BASE_INCS + B.PRE)
    print(f"=== euser ({B.ARCH}): {len(srcs)} sources")
    jobs = [(s, os.path.join(work, f"{i:03d}_{os.path.basename(s)}.o"), flags) for i, s in enumerate(srcs)]
    if _x86(B):     # the DLL entry (UID3 euser's)
        jobs.append((os.path.join(B.XU, "xu_dll.cpp"), os.path.join(work, "rt_entry.o"),
                     flags + [f"-DDLL_UID3=0x{EUSER_UID3:08x}"]))
    import concurrent.futures as cf
    failed = []
    with cf.ThreadPoolExecutor(B.JOBS) as ex:
        for src, rc, out in ex.map(lambda j: B.compile_one(*j), jobs):
            if rc:
                failed.append((src, out))
    for src, out in failed[:12]:
        errs = [l for l in out.splitlines() if "error" in l][:3]
        print(f"  COMPILE FAIL {src}")
        for l in errs:
            print("      " + l[-220:])
    if failed:
        print(f"  {len(failed)}/{len(jobs)} TUs failed")
        return 1
    if B.COMPILE_ONLY:
        return 0
    supc = _run([_tool(B, "g++")] + (["-m64"] if _x86(B) else []) + ["-print-file-name=libsupc++.a"]).stdout.strip()
    r = _run([_tool(B, "ar"), "x", supc, *SUPCXX_MEMBERS], cwd=os.path.join(work, "supc"))
    if r.returncode:
        raise SystemExit("libsupc++ members: " + r.stderr[-500:])
    objs = [o for _, o, _ in jobs] + [os.path.join(work, "supc", m) for m in SUPCXX_MEMBERS]
    lib = os.path.join(work, "libeuser.a")
    if os.path.exists(lib):
        os.remove(lib)
    r = _run([_tool(B, "ar"), "rcs", lib, *objs])
    if r.returncode:
        raise SystemExit("ar: " + r.stderr[-500:])
    elf = os.path.join(work, "euser.elf")
    lgcc = _run([_tool(B, "gcc")] + (["-m64"] if _x86(B) else []) + ["-print-libgcc-file-name"]).stdout.strip()
    r = _run([_tool(B, "g++"), *_ld_flags(B), "-Wl,-e,_E32Dll", "-Wl,--whole-archive", lib, "-Wl,--no-whole-archive",
              lgcc, "-o", elf])
    if r.returncode:
        print("\n".join(l for l in r.stderr.splitlines() if "warning" not in l)[-3000:])
        return 1
    defined = _syms(B, elf, "--defined-only")
    fz = _frozen(B, "euser")
    frozen = [l.strip() for l in open(fz) if l.strip()] if os.path.isfile(fz) else None
    names, extra = lp64_def.freeze(os.path.join(B.EKA, "eabi", "euseru.def"), defined, frozen)
    with open(os.path.join(work, "euser.lp64.add"), "w", newline="\n") as fh:
        fh.write("\n".join(extra) + "\n")
    img = P64.build(elf, names, "_E32Dll", False, uid3=EUSER_UID3)
    out = os.path.join(B.IMG_OUT, "euser.dll")
    with open(out, "wb") as fh:
        fh.write(img)
    shutil.copyfile(elf, out + ".elf")
    with open(out + ".lp64.def", "w", newline="\n") as fh:
        fh.write("\n".join(names) + "\n")
    print(f"  wrote {os.path.relpath(out, B.BUILD)} ({len(img)} B, {len(names) - len(extra)} euseru.def ordinals, "
          f"{len(extra)} additions)")
    return 0

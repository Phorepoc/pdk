# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""lp64link -- the 64-bit (LP64) back end of build_mmp_x32.py (--arch x64 | arm64).

build_mmp_x32.py compiles a component exactly as for x32 (the same registry entry, .mmp, sources and code-generation
rules; its arch table supplies the compiler and machine options). This module does what differs after that:

  * runtime(): the objects linked into every image -- the arch's DLL / EXE entry point (core os/toolchain/<arch>, or the
    x86 family's x32/x64user on x64), the image's own operator new/delete (gcchelp.cpp) and, for a DLL, the real
    Dll::Tls / Dll::FileName (up_dll_tls.cpp, up_dll_file.cpp);
  * link(): an ET_DYN (-shared, lp64_image.ld) against the providers' ELFs, so every reference into another DLL is a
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
import re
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

# The file server and the HAL client: no registry entry and no .mmp of their own on x32 either (the x32 builders are
# build_efsrv_x32.py, build_hal_x32.py, build_efile_x32.py, called by the ROM recipe). Here they are built by
# build_base() in every bulk build, right after euser, because nearly every component imports efsrv. Their sources
# are core's os/toolchain/user64/<name>.tus (the .mmh lists); uids and export tables are the 2010 mmps' and defs'.
_FS = "userlibandfileserver/fileserver"
BASE = {
    "hal": dict(rom="hal.dll", exe=False, uid2=0x1000008D, uid3=0x100039E8, def_="halservices/hal/eabi/halu.def",
                libs=["euser"], defs=[]),
    "efsrv": dict(rom="efsrv.dll", exe=False, uid2=0x1000008D, uid3=0x100039E4, def_=_FS + "/eabi/efsrvu.def",
                  libs=["euser", "hal"], defs=[]),
    "efile": dict(rom="efile.exe", exe=True, uid2=0x1000008D, uid3=0x100039E3, def_=_FS + "/eabi/efileu.def",
                  libs=["euser", "efsrv", "hal"], defs=["-DSYMBIAN_DISTINCT_LOCALE_MODEL", "-DSYMBIAN_ENABLE_FAT_DIRECTORY_OPT"],
                  stack=0x5000, heap=(0x1000, 0x800000),
                  # the loader's answer for a driver built into the kernel (efile.tus: ldr_builtin_devices.cpp, as
                  # build_efile_exe.py links the 32-bit one): LoadLogicalDevice of it = KErrAlreadyExists
                  wraps=["_ZN8E32Image11LoadCodeSegERK7RLdrReq"]),
}
BASE_ORDER = ["euser", "hal", "efsrv", "efile"]       # providers first: what a bulk build links before the registry's

# key -> the LIBRARY stems that were not built when it was linked (their imports went to stubs); relink() links each
# again once one of them exists (a provider built later in the same pass, or an import cycle such as fntstr/fbscli)
WAITING: dict = {}


def _run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", **kw)


def _x86(B) -> bool:
    return B.A["cpu"] == "-D__CPU_X86"


def _tool(B, name: str) -> str:
    return B.A["prefix"] + name


def _ld_flags(B) -> list[str]:
    return (["-m64"] if _x86(B) else []) + LF + ["-Wl,-T," + os.path.join(B.HERE, "lp64_image.ld")]


def runtime(B, m, comp, uid3: int = 0):
    """(entry source, [(source, extra flags)]) for one image."""
    rt = []
    if m.is_exe:
        entry = os.path.join(B.XU, "xu_exe_own.cpp" if comp.get("own_entry") else "xu_exe.cpp") if _x86(B) else os.path.join(B.RUNTIME, "exe_entry.cpp")
        entry = (entry, [])
    else:
        uid3 = uid3 or (m.uids[1] if len(m.uids) > 1 else 0)
        entry = (os.path.join(B.XU, "xu_dll_own.cpp" if comp.get("own_entry") else "xu_dll.cpp"), [f"-DDLL_UID3=0x{uid3:08x}"]) if _x86(B) else \
            (os.path.join(B.RUNTIME, "dll_entry.cpp"), [])
    if not comp.get("own_new"):
        rt.append((B.lp64_source(os.path.join(B.EKA, "common", "gcchelp.cpp")), []))
    if not m.is_exe and not (comp.get("own_entry") and _x86(B)):     # (xu_dll_own.cpp has them)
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


def _weak_undefined(B, elf: str) -> set[str]:
    """The names the image only refers to weakly: without a provider their address is 0, and the code asks for that."""
    return {p[-1] for p in (l.split() for l in _run([_tool(B, "nm"), "-D", "--undefined-only", elf]).stdout.splitlines())
            if len(p) == 2 and p[0] in "wv"}


def _twins(B) -> dict:
    """{component: its shipped twin} -- a registry entry with rom_as="<x>.dll" is staged in the ROM under component x's
    name (ws32_nga for ws32 in an NGA ROM, alfdecoderserverclient_real for the null alfdecoderserverclient)."""
    t = getattr(B, "_lp64_twins", None)
    if t is None:
        t = {}
        for k, c in B.C.COMPONENTS.items():
            base = (c.get("rom_as") or "").rsplit(".", 1)[0].lower()
            if base and base != k and base in B.C.COMPONENTS:
                t[base] = k
        B._lp64_twins = t
    return t


def _provider(B, stem: str):
    """(rom, elf, export list) of a LIBRARY entry, or None when it is not built for this architecture. A component with
    a shipped twin (_twins) is linked against the twin: the release's image, a superset numbered alike (_twin_frozen),
    whose soname is the shared ROM name. Until the twin is built, the component itself."""
    twin = _twins(B).get(stem)
    if twin:
        p = _provider_of(B, twin)
        if p:
            return (B.C.COMPONENTS[twin]["rom_as"], p[1], p[2])	# imported under the ROM name it is staged as
    return _provider_of(B, stem)


def _provider_of(B, stem: str):
    if stem == "euser":
        rom = "euser.dll"
    elif stem in BASE:
        rom = BASE[stem]["rom"]
    elif stem in B.C.COMPONENTS:
        mm = B.MMP.parse(os.path.join(B.MMP.BASE, B.mmp_of(B.C.COMPONENTS[stem])), B.MMP_DEFS)
        rom = B.C.rom_name(stem, mm.targettype)
    else:
        return None
    elf, lst = os.path.join(B.IMG, rom + ".elf"), os.path.join(B.IMG, rom + ".lp64.def")
    return (rom, elf, lst) if os.path.isfile(elf) and os.path.isfile(lst) else None


def _frozen(B, key: str) -> str:
    return os.path.join(B.RUNTIME, "defs", key.lower() + ".add")


def _read_frozen(path: str) -> list[str] | None:
    return [l.strip() for l in open(path) if l.strip()] if os.path.isfile(path) else None


def _twin_frozen(B, key: str) -> list[str] | None:
    """The frozen LP64 additions of `key`. An NGA twin (ws32_nga, bitgdi_nga ...) is staged under its classic name in an
    NGA ROM, where every client linked against the classic image imports from it BY ORDINAL: the pair must number its
    exports alike. So does every registry rom_as pair (_twins: alfdecoderserverclient and its _real). Their .def parts
    are the same 2010 file; the additions are one list for both -- the shipped twin's frozen order, then the other's own names (the NGA image has no export there, as the 32-bit NGA def's ABSENT entries). Each
    frozen apart, ws32's RWindowGroup::Construct sat 7 ordinals from ws32_nga's (arm64 NGA r70: every client's
    CreateWindowGroup came from another export, WSERV panicked them EWservPanicWindow)."""
    twins = _twins(B)
    if key in twins:
        nga, classic = twins[key], key
    else:
        base = next((b for b, t in twins.items() if t == key), None)
        if base is None:
            return _read_frozen(_frozen(B, key))
        nga, classic = key, base
    fn, fc = _read_frozen(_frozen(B, nga)), _read_frozen(_frozen(B, classic))
    if fn is None or fc is None:
        return _read_frozen(_frozen(B, key))
    seen = set(fn)
    return fn + [x for x in fc if x != "-" and x not in seen]


def _exports(B, key, comp, m, defined: set[str], work: str) -> list[str]:
    if m.is_exe and m.targettype != "exexp":       # (an exexp EXE exports by its .def, as a DLL: efile)
        return []
    defp = ((B.MMP.nocase(os.path.join(B.MMP.BASE, comp["def"])) or os.path.join(B.MMP.BASE, comp["def"]))
            if "def" in comp else m.def_path())
    if m.targettype == "plugin" and "def" not in comp and not m.deffile:
        return ["_Z24ImplementationGroupProxyRi"]           # ECOM: ordinal 1
    fixed = {"ani": "_Z15CreateCAnimDllLv", "fsy": "CreateFileSystem"}.get(m.targettype)
    if fixed and not (defp and os.path.isfile(defp)):
        return [fixed] + sorted(defined - {fixed})
    frozen = _twin_frozen(B, key)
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


def _typeinfo_object(B, work: str, names: list[str]) -> str:
    """A hidden leaf __class_type_info {vptr, name} for every typeinfo no provider exports (the x32 link's rule)."""
    s = os.path.join(work, "lp64_typeinfo.s")
    with open(s, "w", newline="\n") as fh:
        fh.write('\t.section .data.rel.ro.synth_typeinfo,"aw"\n\t.balign 8\n')
        for i, n in enumerate(names):
            # (vptr = the vtable's address point: past offset-to-top and the typeinfo slot, two 8-byte words)
            fh.write(f"\t.globl {n}\n\t.hidden {n}\n{n}:\n\t.quad _ZTVN10__cxxabiv117__class_type_infoE+16\n"
                     f"\t.quad .Ltin{i}\n")
        fh.write('\t.section .rodata.synth_typeinfo_names,"a"\n')
        for i, n in enumerate(names):
            fh.write(f'.Ltin{i}:\n\t.asciz "{n[4:]}"\n')
        fh.write('\t.section .note.GNU-stack,"",%progbits\n')
    o = s + ".o"
    r = _run([B.CC] + (["-m64"] if _x86(B) else []) + ["-c", s, "-o", o])
    if r.returncode:
        raise SystemExit("typeinfo object: " + r.stderr[-800:])
    return o


def _records(out: str, stubs=(), waiting=()) -> None:
    """The sidecars tools/stub_audit.py reads (as the x32 images'): <image>.meta (marks a component image) and
    <image>.linkstubs (every name the image calls that no provider exports: each is a local stub that panics), and
    <image>.stubs (the LIBRARYs not built when it was linked)."""
    with open(out + ".meta", "w", newline="\n") as fh:
        fh.write("p64=1")
    with open(out + ".linkstubs", "w", newline="\n") as fh:
        fh.write("".join(n + "\n" for n in sorted(set(stubs))))
    with open(out + ".stubs", "w", newline="\n") as fh:
        fh.write("\n".join(sorted(waiting)) + "\n")


def _pack(B, key, comp, m, rom, elf, entry, exports, imports, uid2, uid3, work, stubs=()):
    kw = {}
    if m.is_exe:
        # the x32 rule: EPOCSTACKSIZE was sized for 32-bit frames; twice the declared size, a floor and a cap
        stack = comp.get("stack") or min(max(2 * (m.stack or 0), B.DEFAULT_STACK), 0x14000)
        kw = dict(heap=(m.heap[0] or 0x1000, comp.get("heap_max") or max(m.heap[1] or 0x100000, 0x800000)), stack=stack)
    img = P64.build(elf, exports, entry, m.is_exe, uid2=uid2, uid3=uid3, imports=imports, caps=m.cap_bits(), vid=m.vendorid, **kw)
    out = os.path.join(B.IMG_OUT, rom)
    with open(out, "wb") as fh:
        fh.write(img)
    shutil.copyfile(elf, out + ".elf")
    with open(out + ".lp64.def", "w", newline="\n") as fh:
        fh.write("\n".join(exports) + "\n")
    _records(out, stubs, WAITING.get(key, ()))
    print(f"  wrote {os.path.relpath(out, B.BUILD)} ({len(img)} B, {sum(1 for e in exports if e != '-')} exports, "
          f"imports from {len(imports)} DLLs)")
    return 0


def _def_names(path: str) -> list[str]:
    """the export names of a Symbian .def (`name @ n ...`; ABSENT entries are skipped)"""
    out = []
    for l in open(path, encoding="utf-8", errors="replace"):
        p = l.split()
        if len(p) >= 3 and p[1] == "@" and "ABSENT" not in p:
            out.append(p[0])
    return out


# The C++ exception runtime: pheeh.dll (os/src/pheeh: libgcc_eh + libsupc++'s ABI half), the process's one unwinder.
EH_RUNTIME = "pheeh"
EH_NAMES = re.compile(r"^(__cxa_\w+|_Unwind_\w+|__gxx_personality_v0|_ZSt9terminatev|_ZSt10unexpectedv|"
                      r"_ZSt13set_terminatePFvvE|_ZSt14set_unexpectedPFvvE|_ZSt18uncaught_exceptionv|"
                      r"_ZSt19uncaught_exceptionsv|_ZTISt9exception|_ZTVSt9exception|_ZNSt9exceptionD\w+|"
                      r"_ZTISt13bad_exception|_ZTVSt13bad_exception|_ZNKSt9exception4whatEv)$")


def link(B, key, comp, m, rom, work, objs, archives, uid2, uid3, flags, rt_flags, ehdll, sys_archives=()) -> int:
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
        WAITING[key] = set(missing)         # relink() links it again once one of them is built
    else:
        WAITING.pop(key, None)
    provided = {}

    def provide(p):
        for n in P64.read_def(p[2]):
            if n != "-":
                provided.setdefault(n, p[0])
    for p in provs:
        provide(p)
    elf = os.path.join(work, key + ".elf")
    gxx = _tool(B, "g++")
    # the soname is the image name: an importer's DT_NEEDED is then "euser.dll", not this build tree's path
    # (a shipped twin's soname is the ROM name it is staged under: rom_as)
    soname = (B.C.COMPONENTS.get(key) or {}).get("rom_as") or rom if key in _twins(B).values() else rom
    base = [gxx, *_ld_flags(B), f"-Wl,-soname,{soname}", f"-Wl,-e,{entry}", f"-Wl,-u,{entry}"] + \
        (["-Wl,--gc-sections"] if m.is_exe else []) + comp.get("ldflags", []) + \
        [f"-Wl,--wrap={n}" for n in comp.get("link_wrap", [])]   # (registry link_wrap: phgl's one GL heap, as on x32)
    # x32_sys_archives (pheeh: the architecture's libgcc_eh.a + libsupc++.a): every name its .def exports is pulled in
    force = []
    if sys_archives:
        names = _def_names(os.path.join(B.MMP.BASE, comp["def"])) if "def" in comp else []
        archives = list(archives) + list(sys_archives)
        force = ["-Wl,-u," + n for n in names]
    elif not m.is_exe and (comp.get(f"{B.ARCH}_archives") or comp.get("x32_archives")):
        # a DLL made of prebuilt archives (Pango, GTK): only the members that define its .def's names, as in the x32 link
        # (an archive is searched for what is still undefined: without these the DLL came out empty)
        defp = os.path.join(B.MMP.BASE, comp["def"]) if "def" in comp else m.def_path()
        have = {p[2] for a in archives for p in (l.split() for l in _run([_tool(B, "nm"), "--defined-only", a]).stdout.splitlines()) if len(p) == 3}
        force = ["-Wl,-u," + n for n in (_def_names(defp) if defp and os.path.exists(defp) else []) if n in have]
    # an image that throws or catches (eh, or a reference to the exception runtime): its .eh_frame_hdr is the exception
    # descriptor of its P64 image (p64image.py), which the kernel hands pheeh's _dl_find_object
    if ehdll or sys_archives:
        base.append("-Wl,--eh-frame-hdr")
    grp =["-Wl,--start-group", *archives, "-Wl,--end-group"] if archives else []
    inputs = [entry_o] + objs + rt_objs + grp + [e for _, e, _ in provs]

    def ld(extra):
        r = _run(base + force + inputs + extra + ["-lgcc", "-o", elf])
        if r.returncode:
            print(r.stderr[-3000:])
            raise SystemExit(f"{key}: link failed")
    ld([])
    und = sorted(_syms(B, elf, "--undefined-only") - set(provided) - {""})
    # The exception runtime is imported from pheeh.dll whatever the mmp's LIBRARY list says (the 32-bit ARM build takes
    # it from the compiler's runtime DLLs, x32 adds pheeh.lib for eh=True): any reference to it links against pheeh
    if key != EH_RUNTIME and any(EH_NAMES.match(n) for n in und):
        p = _provider(B, EH_RUNTIME)
        if p:
            provs.append(p)
            provide(p)
            inputs.append(p[1])
            if "-Wl,--eh-frame-hdr" not in base:
                base.append("-Wl,--eh-frame-hdr")
            ld([])
            und = sorted(_syms(B, elf, "--undefined-only") - set(provided) - {""})
        else:
            WAITING.setdefault(key, set()).add(EH_RUNTIME)   # relink() once pheeh is built
    # A typeinfo no provider exports (most providers are -fno-rtti, and no frozen .def lists one): a synthesized leaf
    # __class_type_info, as the x32 link (build_mmp_x32.py). libsupc++ compares typeinfos by NAME, so a leaf with the right
    # name matches; its vptr is the real __class_type_info vtable (euser's export), since dynamic_cast walks through it.
    ti = [n for n in und if n.startswith("_ZTI")]
    und = [n for n in und if not n.startswith("_ZTI")]
    # a weak name nobody provides is 0 (libstdc++'s transactional memory helpers), never a stub: "is it there?" would be answered yes
    weak = _weak_undefined(B, elf).intersection(und) if _x86(B) else set()
    if weak:
        print(f"  {len(weak)} weak names without a provider: 0")
        und = [n for n in und if n not in weak]
        base.append("-Wl,-z,nodynamic-undefined-weak")
        ld([])
    extra = []
    if ti:
        ctvt = "_ZTVN10__cxxabiv117__class_type_infoE"
        if ctvt not in provided:
            p = _provider(B, "euser")
            if p and p not in provs:
                provs.append(p)
                provide(p)
                inputs.append(p[1])
        extra.append(_typeinfo_object(B, work, ti))
    # a DLL serves every frozen .def ordinal it does not build with __unimpl_export (a call panics), as the x32 build
    # does: an importer of such an ordinal loads, where an empty entry stops the loader (P64Import, EP64ErrImports)
    stubs = und + ([] if m.is_exe else ["__unimpl_export"])
    if not m.is_exe and "_ZN4User9InvariantEv" not in provided and key != "euser":
        p = _provider(B, "euser")
        if p and p not in provs:
            provs.append(p)
            provide(p)
            inputs.append(p[1])
    if und:
        print(f"  {len(und)} link stubs (no provider exports them)")
    if stubs:
        extra.append(_stub_object(B, work, stubs))
    if extra:
        ld(extra)
    defined = _syms(B, elf, "--defined-only")
    exports = _exports(B, key, comp, m, defined, work)
    by_dll = {}
    for rom_p, _elf, lst in provs:
        by_dll[rom_p] = P64.read_def(lst)
    imports = sorted(by_dll.items())
    return _pack(B, key, comp, m, rom, elf, entry, exports, imports, uid2, uid3, work, und)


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
    r = _run([_tool(B, "g++"), *_ld_flags(B), "-Wl,-soname,euser.dll", "-Wl,-e,_E32Dll",
              "-Wl,--whole-archive", lib, "-Wl,--no-whole-archive",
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
    _records(out)
    print(f"  wrote {os.path.relpath(out, B.BUILD)} ({len(img)} B, {len(names) - len(extra)} euseru.def ordinals, "
          f"{len(extra)} additions)")
    return 0


class _BaseMmp:
    """What link() and _pack() read of a parsed .mmp, for the BASE images (which have no registry entry)."""

    def __init__(self, key, b):
        self.target, self.is_exe = b["rom"], b["exe"]
        self.targettype = "exexp" if b["exe"] else "dll"
        self.uids = [b["uid2"], b["uid3"]]
        self.libs = [l + ".lib" for l in b["libs"]]
        self.deffile = b["def_"]
        self.stack = b.get("stack", 0)
        self.heap = b.get("heap", (0, 0))
        self.vendorid = 0x70000001                             # the three programs' mmps: VENDORID 0x70000001

    def def_path(self):
        return None

    def cap_bits(self):
        """none in the header: the kernel's ROM builder gives a base image (efile) every capability, as rombuild.py does"""
        return 0


def _hal_tables(B, work: str) -> list[str]:
    """hal_values.cpp + hal_config.cpp from the board's hal/values.hda and hal/config.hcf (os/board/hal of the merged
    os/ tree; a board with only config_extra.hcf: syborg's tables plus those lines, as the 32-bit HAL; a core build
    without a board: the 2010 template variant's), by the 2010 generator halcfg.pl."""
    import re
    hal = os.path.join(B.KHS, "halservices", "hal")
    board = os.path.join(B.OS_ROOT, "board", "hal")
    extra = os.path.join(board, "config_extra.hcf")
    if os.path.isfile(os.path.join(board, "values.hda")):
        base = board
    elif os.path.isfile(extra):
        from paths import SYMBIAN
        base = os.path.join(SYMBIAN, "symbian-2010", "oss.FCL.sf.adapt.Qemu", "baseport", "syborg", "hal")
    else:
        base = os.path.join(B.KHS, "bsptemplate", "asspandvariant", "template_variant", "hal")
    # config.hcf + the board's config_extra.hcf, by build_hal_device.py's rule: a line for an attribute the base already
    # names replaces that line (halcfg.pl takes each attribute once), any other line is added
    with open(os.path.join(base, "config.hcf"), encoding="latin-1") as f:
        hcf = f.read().replace("\r\n", "\n").rstrip("\n") + "\n"
    if base != board and os.path.isfile(extra):
        with open(extra, encoding="latin-1") as f:
            for line in f.read().splitlines():
                m = re.match(r"\s*(E\w+)\s*=", line)
                if m and re.search(r"(?m)^\s*" + m.group(1) + r"\s*=.*$", hcf):
                    hcf = re.sub(r"(?m)^\s*" + m.group(1) + r"\s*=.*$", lambda _m: line, hcf)
                elif line.strip():
                    hcf += line + "\n"
    os.makedirs(work, exist_ok=True)
    merged = os.path.join(work, "config.hcf")
    if not os.path.isfile(merged) or open(merged, encoding="latin-1").read() != hcf:
        with open(merged, "w", encoding="latin-1", newline="\n") as f:
            f.write(hcf)
    out = []
    for opt, src, name in (([], os.path.join(base, "values.hda"), "hal_values.cpp"), (["-x"], merged, "hal_config.cpp")):
        dst = os.path.join(work, name)
        r = _run(["perl", os.path.join(hal, "halcfg.pl"), *opt, os.path.join(hal, "inc", "hal_data.h"),
                  src, dst + ".new"])
        if r.returncode:
            raise SystemExit(f"halcfg.pl {os.path.basename(src)}: {(r.stdout + r.stderr)[-600:]}")
        # unchanged content keeps the file (and so the object's cache key) as it was
        if not os.path.isfile(dst) or open(dst, "rb").read() != open(dst + ".new", "rb").read():
            os.replace(dst + ".new", dst)
        else:
            os.remove(dst + ".new")
        out.append(dst)
    # <kernel/hal_int.h> (hal_main.cpp, userhal.cpp): the export step puts it in epoc32/include/kernel; linked here from
    # the HAL's own inc/ so the HAL does not depend on that step
    link = os.path.join(B.LP64_INC, "kernel", "hal_int.h")
    if not os.path.lexists(link):
        os.makedirs(os.path.dirname(link), exist_ok=True)
        os.symlink(os.path.join(hal, "inc", "hal_int.h"), link)
    return out


def build_base(B, key: str) -> int:
    """hal.dll, efsrv.dll or efile.exe for this architecture (BASE): the sources of os/toolchain/user64/<key>.tus,
    each through the LP64 shims and the source view, compiled with the component flags, linked as any component."""
    b = BASE[key]
    m = _BaseMmp(key, b)
    work = os.path.join(B.WORK_ROOT, key)
    os.makedirs(work, exist_ok=True)
    os.makedirs(B.IMG_OUT, exist_ok=True)
    srcs = []
    for line in open(os.path.join(B.OS_ROOT, "toolchain", "user64", key + ".tus")):
        t = line.split("#")[0].strip()
        if t:
            # "os:<path>" = a file of the merged os/ tree (the 32-bit build's own additions), else the kernelhwsrv checkout
            p = os.path.join(B.OS_ROOT, t[3:]) if t.startswith("os:") else os.path.join(B.KHS, t)
            if not os.path.isfile(p):
                raise SystemExit(f"{key}.tus: {t} does not exist")
            srcs.append(B.lp64_source(p))
    if key == "hal":
        srcs += _hal_tables(B, work)
        # + the board's own handler TUs (board/hal/*.cpp: a handler its config.hcf names that userhal.cpp lacks, e.g. the
        # PC board's GetDisplayNumberOfScreens), as the 32-bit HAL (core os/toolchain/x32/hal_census_x32.sh)
        board = os.path.join(B.OS_ROOT, "board", "hal")
        if os.path.isdir(board):
            srcs += [B.lp64_source(os.path.join(board, f)) for f in sorted(os.listdir(board)) if f.endswith(".cpp")]
    print(f"=== {key}: {b['rom']} ({m.targettype}) -> {b['rom']}   [{len(srcs)} sources]")
    fs = os.path.join(B.KHS, *_FS.split("/"))
    quote = [os.path.join(fs, d) for d in ("inc", "sfile", "sfsrv", "ftrace")]
    dirs = [os.path.join(fs, d) for d in ("sfsrv", os.path.join("sfsrv", "traces"), "sfile", os.path.join("sfile", "traces"),
                                          "inc", "ftrace", "srom", "sfat32")]
    dirs.append(os.path.join(B.KHS, "halservices", "hal", "src"))
    kind = "-D__EXE__" if m.is_exe else "-D__DLL__"
    flags = (B.BASE_FLAGS + B.BASE_DEFS + [kind] + b["defs"]
             + [x for d in quote for x in ("-iquote", B.lp64_dir(d))]
             + [f"-I{B.lp64_dir(d)}" for d in dirs] + B.BASE_INCS + B.PRE)
    rt_flags = B.BASE_FLAGS + B.BASE_DEFS + [kind] + B.BASE_INCS + B.PRE
    entry_src, rt = runtime(B, m, {}, b["uid3"])
    jobs = [(s, os.path.join(work, f"{i:03d}_{os.path.basename(s)}.o"), flags) for i, s in enumerate(srcs)]
    objs = [o for _, o, _ in jobs]
    jobs.append((entry_src[0], os.path.join(work, "rt_entry.o"), rt_flags + entry_src[1]))
    jobs += [(s, os.path.join(work, "rt_" + os.path.basename(s) + ".o"), rt_flags + extra) for s, extra in rt]
    import concurrent.futures as cf
    failed = []
    with cf.ThreadPoolExecutor(B.JOBS) as ex:
        for src, rc, out in ex.map(lambda j: B.compile_one(*j), jobs):
            if rc:
                failed.append((src, out))
    for src, out in failed[:12]:
        print(f"  COMPILE FAIL {src}")
        for l in [l for l in out.splitlines() if "error" in l][:3]:
            print("      " + l[-220:])
    if failed:
        print(f"  {len(failed)}/{len(jobs)} TUs failed")
        return 1
    if B.COMPILE_ONLY:
        return 0
    comp = {"def": os.path.join(B.KHS, *b["def_"].split("/"))}
    if m.is_exe:
        comp.update(stack=b["stack"], heap_max=b["heap"][1])
    comp["ldflags"] = [f"-Wl,--wrap={w}" for w in b.get("wraps", [])]
    return link(B, key, comp, m, b["rom"], work, objs, [], b["uid2"], b["uid3"], flags, rt_flags, False)


def relink(B, build_one, passes: int = 4) -> int:
    """Link again what was linked before a provider of its existed (its imports from that provider went to stubs):
    a provider later in the bulk order, or an import cycle (fntstr and fbscli import each other). The objects are
    reused (objcache), so a pass only links. The x32 build does the same with `phe component stale`."""
    rc = 0
    for n in range(1, passes + 1):
        keys = sorted(k for k, miss in WAITING.items() if any(_provider(B, st) for st in miss))
        if not keys:
            break
        print(f"relink pass {n}: {len(keys)}: {' '.join(keys)[:300]}")
        for k in keys:
            try:
                rc |= build_one(k)
            except (SystemExit, Exception) as e:     # noqa: BLE001 -- one failure must not stop the pass
                print(f"  FAILED: {str(e)[:1500]}")
                rc = 1
                WAITING.pop(k, None)
    return rc

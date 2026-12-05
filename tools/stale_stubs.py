# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""stale_stubs -- images linked BEFORE a provider of theirs existed.

    python3 tools/stale_stubs.py        # lists them; relink with build_mmp_x32.py <key> ...

build_mmp_x32.py turns the imports of a LIBRARY with no built provider into link stubs (__unimpl_export -> panic
EUSRNIMP when called) and records those libraries in <image>.stubs. When the provider is registered and built
LATER, the earlier image still calls the stub -- Control Panel died that way (the GS Call plug-in, linked before
psui existed). This lists every image whose .stubs names a library that now has a built image.
Images built before .stubs existed are not covered (their record is missing: relink them once, or run --all).
arm64/x64 (PHOREPOC_ARCH): imports bind by NAME there (<image>.lp64.def), so an image also goes stale when a name it
stubbed (<image>.linkstubs) is now exported by some built image -- a provider rebuilt with a changed signature (the
EGL handles became pointer-sized) after a compile shard linked its caller against the base layer's old exports.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "emitter"))
from paths import BUILD  # noqa: E402
import components as C  # noqa: E402
import mmp as MMP  # noqa: E402

ARCH = os.environ.get("PHOREPOC_ARCH", "x32")
LP64 = ARCH in ("arm64", "x64")
IMG = os.path.join(BUILD, ARCH + "img" if LP64 else "x32img")
# PHOREPOC_S4=1: the Symbian^4 keys' images live in their own tree; a provider may be in either
IMG_S4 = os.path.join(BUILD, "qt48" if os.environ.get("PHOREPOC_QT48") == "1" else "s4", "x32img")
S4_KEYS = set(__import__("components_s4").COMPONENTS) if os.environ.get("PHOREPOC_S4") == "1" else set()


def built_rom(stem: str):
    """(image dir, rom name) of a built component, else None."""
    if stem not in C.COMPONENTS:
        return None
    comp = C.COMPONENTS[stem]
    try:
        m = MMP.parse(os.path.join(MMP.BASE, comp.get("x32_mmp", comp["mmp"])))
    except Exception:
        return None
    rom = C.rom_name(stem, m.targettype)
    d = IMG_S4 if stem in S4_KEYS else IMG
    return (d, rom) if os.path.isfile(os.path.join(d, rom)) else None


def fn(name: str):
    """A mangled free function's name without its parameter types (_Z15do_eglTerminatei -> _Z15do_eglTerminate), else None."""
    m = re.match(r"_Z(\d+)", name)
    if not m:
        return None
    end = m.end() + int(m.group(1))
    return name[:end] if end < len(name) else None


def main() -> int:
    stale, missing = [], 0
    for key in C.COMPONENTS:
        built = built_rom(key)
        if not built:
            continue
        rec = os.path.join(built[0], built[1] + ".stubs")
        if not os.path.isfile(rec):
            missing += 1
            continue
        libs = [l for l in open(rec).read().split() if l]
        now = [l for l in libs if built_rom(l)]
        if now:
            stale.append((key, now))
    if LP64:
        exported = set()
        for f in os.listdir(IMG) if os.path.isdir(IMG) else []:
            if f.endswith(".lp64.def"):
                exported.update(l.split()[0] for l in open(os.path.join(IMG, f), errors="replace") if l.strip())
        # the same function exported with other parameter types: a header the caller was compiled against changed (LP64 EGL
        # handles int -> long left libegl_sw's do_egl* stubbed); the rebuild recompiles it (objcache sees the header)
        exported_fn = {fn(n) for n in exported} - {None}
        named = {k for k, _ in stale}
        # from the records in the image directory, not the mmps: an mmp that does not parse here (an include its
        # preprocessing needs) must not hide its image (libegl_sw's do_egl* stubs went unseen)
        by_rom = {}
        for key, comp in C.COMPONENTS.items():
            for r in ([comp["rom"]] if "rom" in comp else [key + ".dll", key + ".exe"]):
                by_rom.setdefault(r.lower(), key)
        for f in sorted(os.listdir(IMG)) if os.path.isdir(IMG) else []:
            if not f.endswith(".linkstubs"):
                continue
            key = by_rom.get(f[:-len(".linkstubs")].lower())
            side = os.path.join(IMG, f)
            if not key or key in named:
                continue
            now = sorted(n for n in open(side).read().split() if n in exported or (fn(n) and fn(n) in exported_fn))
            if now:
                stale.append((key, now[:3] + (["..."] if len(now) > 3 else [])))
    for key, libs in stale:
        print(f"{key}: relink -- {', '.join(libs)} now built")
    print(f"{len(stale)} stale image(s); {missing} built image(s) have no .stubs record yet")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())

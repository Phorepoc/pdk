# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""casefix -- make the case-insensitive source tree usable on a case-sensitive file system.

The 2010 source was written for Windows: `#include <f32plugin.h>` finds `F32plugin.h`, `"FbsMessage.h"` finds
`FBSMESSAGE.H`, `<graphics/x.h>` finds `inc/Graphics/x.h`. On Linux those includes fail. This script scans every
#include in the source tree and, for each spelling that names a header under another case, links that spelling into
.casefix/ (`.casefix/FbsMessage.h -> .../FBSMESSAGE.H`). The compiler and the preprocessor search the directory last
(-idirafter), so it only supplies a header the exact-case search did not find. No source file is touched.

    python3 tools/casefix.py [package ...]    (after tools/epoc32_export.py: the exported headers are indexed too)
    python3 tools/casefix.py --all            every package of both source trees (epoc32_export.py --all runs this itself)

The packages (directories of symbian-2010/ or ../symbian-rcl3/<package>) default to the set epoc32_export.py exports;
name more to cover further components. The links go to $PHOREPOC_BUILD/casefix (add it to the compiler with -idirafter).
"""
import os
import re

import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "emitter"))
from paths import SYMBIAN, BUILD, EPOC32_ROOT, OS_ROOT  # noqa: E402

OUT = os.path.join(BUILD, "casefix")
HEADER_EXT = {".h", ".inl", ".hrh", ".mmh", ".rh", ".ra", ".rsg", ".mbg", ".hpp", ".mph", ".inc", ".pan", ".rls", ".loc", ".lag", ".txt"}   # .mbg: the icon id headers (mbg.py writes them lower case; <Muiu.mbg>)
SCAN_EXT = HEADER_EXT | {".cpp", ".c", ".cia", ".rss", ".mmp", ".cc", ".s", ".rssi"}
INCLUDE = re.compile(rb'^\s*#\s*include\s*[<"]([^>"\r\n]+)[>"]', re.M)


def main(pkgs: list[str] | None = None) -> None:
    import epoc32_export
    if pkgs is None:
        pkgs = epoc32_export.all_packages() if sys.argv[1:2] == ["--all"] else sys.argv[1:] or epoc32_export.DEFAULT_PKGS
    inc = os.path.join(EPOC32_ROOT, "include")
    roots = [inc] + [os.path.normpath(os.path.join(SYMBIAN, "symbian-2010", p)) for p in pkgs]
    roots += [os.path.join(OS_ROOT, d) for d in ("src", "toolchain") if os.path.isdir(os.path.join(OS_ROOT, d))]   # our own sources and shims include in the 2010 spelling too
    by_base, by_tail = {}, {}
    scan = []
    default_2010 = {p for p in epoc32_export.DEFAULT_PKGS if "symbian-rcl3" not in p}

    def rank(p: str) -> tuple:
        """which of several same-named headers a bare include means: the exported tree in the order the mmps'
        SYSTEMINCLUDE macros search it (mw/ before platform/mw/: RCL_3 moved AknUtils.h from the 2010 plat API to mw/,
        and the stale 2010 copy in platform/mw/ lacked AknListUtils -> avkon failed), then source dirs, with
        stub packages' copies last (the 2010 fepstub's AknFepUICtrlPinyinPopup.h, a shorter path, broke avkonfep)"""
        if not p.startswith(inc + os.sep):
            # between the two trees' copies of one source header, the line the build compiles that package from:
            # RCL_3, except the symbian-2010 packages of the default set (as epoc32_export orders them) -- the 2010
            # phone engine's pevirtualengine.h lacked TPEPhoneIdentityParameters and the RCL_3 phone engine failed
            parts = p.split(os.sep)
            tree = next((i for i, d in enumerate(parts) if d in ("symbian-2010", "symbian-rcl3")), None)
            pkg = parts[tree + 1] if tree is not None and tree + 1 < len(parts) else ""
            if tree is None:
                pref = 1
            elif parts[tree] == "symbian-rcl3":
                pref = 1 if pkg in default_2010 else 0
            else:
                pref = 0 if pkg in default_2010 else 1
            return (2, 1 if any("stub" in d.lower() for d in parts[:-1]) else 0, pref, len(p))
        d = os.path.dirname(os.path.relpath(p, inc)).replace(os.sep, "/").lower()
        order = ["", "mw", "platform/mw", "platform", "app", "platform/app"]
        return (0, order.index(d), 0) if d in order else (1, d.count("/"), len(d))

    def keep(table: dict, key: str, p: str) -> None:
        if key not in table or rank(p) < rank(table[key]):
            table[key] = p

    for top in roots:
        for root, dirs, files in os.walk(top):
            dirs.sort(key=str.upper); files.sort(key=str.upper)   # NTFS order on every file system (see epoc32_export.py)
            dirs[:] = [d for d in dirs if d != ".git"]
            for f in files:
                ext = os.path.splitext(f)[1].lower()
                p = os.path.join(root, f)
                if ext in HEADER_EXT:
                    low = f.lower()
                    keep(by_base, low, p)
                    keep(by_tail, os.path.basename(root).lower() + "/" + low, p)
                if ext in SCAN_EXT and top != roots[0]:
                    scan.append(p)
    spellings = set()
    for p in scan:
        try:
            data = open(p, "rb").read()
        except OSError:
            continue
        spellings.update(m.group(1).decode("latin-1").strip() for m in INCLUDE.finditer(data))
    os.makedirs(OUT, exist_ok=True)
    n = 0
    for s in sorted(spellings):
        if s.startswith(("/", ".")) or ".." in s:
            continue
        # a Windows spelling (`#include <vg\vgcontext.h>`) is linked under its literal name: a file name may hold a backslash
        parts = s.lower().replace("\\", "/").split("/")
        hit = by_tail.get("/".join(parts[-2:])) if len(parts) > 1 else None
        hit = hit or by_base.get(parts[-1])
        link = os.path.join(OUT, s) if "\\" in s else os.path.join(OUT, *s.split("/"))
        # STLport's internal headers (stdapis/stlportv5/stl/...) are only ever included as <stl/...> by STLport itself: a
        # bare name is never one of them. <features.h> -> stl/config/features.h hid glibc's in the x32 builds that include
        # the host C++ headers (Qt's <exception>: __GLIBC_PREREQ undefined in bits/os_defines.h)
        if hit is not None and len(parts) == 1 and (os.sep + "stl" + os.sep) in hit:
            if os.path.islink(link):
                os.remove(link)         # left by an older run
            continue
        if hit is None:
            continue
        if os.path.islink(link):
            if os.readlink(link) == hit:
                continue
            os.remove(link)             # an older run chose a worse candidate
        elif os.path.lexists(link):
            continue
        os.makedirs(os.path.dirname(link), exist_ok=True)
        try:
            os.symlink(hit, link)
        except OSError as e:            # a backslash name on a file system that cannot hold one (an NTFS bind mount)
            print("casefix: cannot link %s: %s" % (s, e.strerror))
            continue
        n += 1
    print("casefix: %d links in %s" % (n, OUT))


if __name__ == "__main__":
    main()

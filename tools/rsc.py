# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""rsc -- compile a Symbian resource source (.rss) with the REAL rcomp.

What abld's resource step does: cpp-preprocess the .rss (LANGUAGE_SC, the mmp's
include paths, the product-variant hrh) then `rcomp -u` -> .rsc (+ .rsg header).
rcomp is the release's own resource compiler (the toolchain image carries it, with uidcrc, on PATH).

    python3 tools/rsc.py <in.rss> <out.rsc> [--rsg out.rsg] [-I dir ...] [--uid2 N --uid3 N]
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "emitter"))
import mmp as MMP  # noqa: E402
from paths import SYMBIAN  # noqa: E402

RCOMP = shutil.which("rcomp") or "rcomp"


def compile_rss(rss: str, rsc: str, rsg: str | None = None, incs=(), uids=(), lang="SC",
                defs=(), variant_of: str | None = None) -> tuple[bool, str]:
    """-> (ok, log). variant_of: preprocess under the product variant of THAT path (a board delta of a resource
    source is compiled as the file it replaces)."""
    os.makedirs(os.path.dirname(rsc), exist_ok=True)
    rpp = rsc + ".rpp"
    inc_args = []
    for d in [os.path.dirname(rss), *incs, os.path.join(MMP.EPOC32, "include")]:
        inc_args += ["-I", d]
    inc_args += ["-idirafter", SYMBIAN]       # <symbian-2010/...>: our resources including an unmodified one
    r = subprocess.run([MMP.CPP, "-undef", "-nostdinc", "-x", "c", "-w",
                        f"-DLANGUAGE_{lang}", "-D_UNICODE", *[f"-D{d}" for d in defs],
                        *inc_args, "-include", MMP.variant_for(variant_of or rss), rss, "-o", rpp],
                       capture_output=True, text=True, errors="replace")
    if r.returncode:
        return False, "cpp: " + r.stderr[-1500:]
    # a file found through -idirafter is a "system header": cpp tags its line markers with flag 3 (# 12 "f" 1 3), which
    # rcomp reads as a stray token (`Unknown character '"'`). It knows the include flags 1 and 2 only.
    with open(rpp, encoding="latin-1") as fh:
        pp = fh.read()
    fixed = re.sub(r'^(# \d+ "[^"\n]*")((?: \d)+)$',
                   lambda m: m.group(1) + "".join(" " + f for f in m.group(2).split() if f in ("1", "2")),
                   pp, flags=re.M)
    if fixed != pp:
        with open(rpp, "w", encoding="latin-1", newline="") as fh:
            fh.write(fixed)
    args = [RCOMP, "-u", f"-o{rsc}", f"-s{rpp}", f"-i{rss}"]
    if rsg:
        os.makedirs(os.path.dirname(rsg), exist_ok=True)
        args.insert(2, f"-h{rsg}")
    if uids:
        args.insert(2, "-{" + ",".join(f"0x{u:08x}" for u in uids[:2]) + "}")
    r = subprocess.run(args, capture_output=True, text=True, errors="replace")
    ok = r.returncode == 0 and os.path.isfile(rsc)
    return ok, (r.stdout + r.stderr)[-1500:] if ok else r.stdout + r.stderr


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("rss"); ap.add_argument("rsc"); ap.add_argument("--rsg")
    ap.add_argument("-I", action="append", default=[])
    a = ap.parse_args()
    ok, log = compile_rss(os.path.abspath(a.rss), os.path.abspath(a.rsc),
                          a.rsg and os.path.abspath(a.rsg), a.I)
    print(log if not ok else f"ok {os.path.getsize(a.rsc)} B")
    raise SystemExit(0 if ok else 1)

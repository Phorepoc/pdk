# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""rom_part -- rombuild / p64rom arguments for SOME registry components, with everything they link to.

    python3 tools/rom_part.py --images DIR [--skip KEY,KEY...] [--files LIST] [--caps FILE] KEY... > args.txt

x32_rom_args.py lists the whole phone ROM; this is for an image that holds only a few services. For each KEY and each
component it reaches through the libraries its mmp names (providers first):
  * --xip Sys\\Bin\\<rom>, from DIR
  * the files that belong to it: the registration resource of an ECom plug-in, its compiled resources, its `rom_data`
What is started by name or found by ECom is in no library list: name those components too.

--skip = components the caller adds itself (euser, hal, the file server ...). --files = a list of further files, one
`<rom path> = <source>` per line, # comments; <source> as the registry writes it: `baseline/...` is in the Symbian source
trees, anything else in the merged OS tree (core + adaptations).
--caps = where the capabilities of the images go, each from its mmp, as rombuild.py reads them (ROM_CAPS_TSV); a 64-bit
image carries its own.
A component without an image, or a listed file that does not exist, ends the run with an error: nothing is left out silently.
"""
import argparse
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "emitter")]
import paths  # noqa: E402,F401  (finds the registry of core)
import components as C  # noqa: E402
import mmp as MMP  # noqa: E402
import x32_rom_args as R  # noqa: E402


def closure(keys, arch):
    cmd = [sys.executable, os.path.join(HERE, "emitter", "build_mmp_x32.py")]
    if arch:
        cmd += ["--arch", arch]
    r = subprocess.run(cmd + ["--list-closure"] + keys, capture_output=True, text=True)
    lines = [l for l in r.stdout.splitlines() if l and not l.startswith("===")]
    if r.returncode or not lines:
        sys.exit("rom_part: no closure: " + (r.stderr or r.stdout)[-400:])
    return lines[-1].split()


def files(path):
    for line in open(path, encoding="utf-8"):
        line = line.split("#", 1)[0].strip()
        if line:
            rom, _, src = (t.strip() for t in line.partition("="))
            yield rom + "=" + src


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", required=True)
    ap.add_argument("--arch", default="", help="x64, arm64; nothing = x32")
    ap.add_argument("--skip", default="")
    ap.add_argument("--files", action="append", default=[])
    ap.add_argument("--caps")
    ap.add_argument("keys", nargs="+")
    a = ap.parse_args()
    unknown = [k for k in a.keys if k not in C.COMPONENTS]
    if unknown:
        sys.exit("rom_part: not in the registry: " + " ".join(unknown))
    skip = set(a.skip.split(",")) | {"euser"}
    xip, data, missing, caps = [], [], [], {}
    for key in closure(a.keys, a.arch):
        if key in skip:
            continue
        comp = C.COMPONENTS[key]
        data += R.data_args(comp.get("rom_data", []))
        m = MMP.parse(os.path.join(MMP.BASE, comp.get("x32_mmp", comp["mmp"])), R.DEFS)
        rom = C.rom_name(key, m.targettype)
        stem, ext = os.path.splitext(rom)
        for man in (rom, key + ext):
            p = os.path.join(R.ROMFILES, man + ".romfiles")
            if os.path.isfile(p):
                data += R.manifest_args(open(p).read().split())
                break
        if m.targettype == "lib" or comp.get("rsc_only"):
            continue
        img = os.path.join(a.images, rom)
        if not os.path.isfile(img):
            missing.append("%s: no image %s" % (key, img))
            continue
        caps[rom.lower()] = m.cap_bits()
        xip += ["--xip", "Sys\\Bin\\%s=%s" % (rom, R.rel(img))]
        if m.targettype == "plugin":
            rsc = os.path.join(R.PLUGINS, stem + ".rsc")
            if os.path.isfile(rsc):
                data += ["--data", "Resource\\Plugins\\%s.rsc=%s" % (stem, R.rel(rsc))]
            else:
                missing.append("%s: no registration resource %s" % (key, rsc))
    for f in a.files:
        data += R.data_args(files(f))
    seen, out = {}, []
    for opt, spec in zip(data[::2], data[1::2]):
        rom, _, src = spec.partition("=")
        if not os.path.isfile(src):
            missing.append("%s: no file %s" % (rom, src))
        elif seen.setdefault(rom.lower(), os.path.normpath(src)) != os.path.normpath(src):
            missing.append("%s from both %s and %s" % (rom, seen[rom.lower()], src))
        elif spec not in out:
            out += [opt, spec]
    if missing:
        sys.exit("rom_part: " + "\nrom_part: ".join(missing))
    if a.caps:
        with open(a.caps, "w", newline="\n") as fh:
            fh.writelines("%s\t%d\n" % kv for kv in sorted(caps.items()))
    print("\n".join(out + xip))


if __name__ == "__main__":
    main()

# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""byname_audit -- libraries and programs an image loads by name but does not carry.

    python3 tools/byname_audit.py report [--rom ARGS]   # every such name, with the images that mention it
    python3 tools/byname_audit.py check  [--rom ARGS]   # CI: fails on a name without a line in tools/byname.allow (exit 1)

A missing import fails the build. A library that is loaded by name (RLibrary::Load, RProcess::Create, a resource file) does not:
the call returns KErrNotFound on the device, and most callers say nothing. The alarm clock was silent in every public image that
way, because the library with its window (aknalarmservice.dll) was in none of them.

The audit reads the images the ROM stages (the args file `phe image` leaves in the build folder) and collects every
"name.dll" / "name.exe" in them, as 8-bit or 16-bit text. RProcess::Create also takes a name without an ending ("SignalServer"), so
the programs of the source that are in no ROM file are looked for by their bare name too, as a 16-bit text that stands alone.
A name that no ROM file carries needs a line in tools/byname.allow:

    <name> <reason>

with a reason defined at the top of that file. The boards differ (one has a modem, another none), so a line that a board does not
need is not an error; `report` marks the names with their reasons.

A repository of the build (core or a layer) can also say what must NOT be in an image, one text per line in its
registry/not_in_images.txt:

    <text> <reason>

The audit fails on an image that contains the text (8-bit): a library that was replaced and came back with a static link, say.
"""
import collections
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "emitter"))
from paths import ADAPTATION_REGISTRIES, BUILD, CORE  # noqa: E402

ALLOW = os.path.join(HERE, "byname.allow")
ROM_ARGS = (os.path.join("rom", "p64work", "rom.args"), os.path.join("rom", "full.args"))
BINARY = (".dll", ".exe", ".ldd", ".pdd", ".fsy", ".fxt", ".prt", ".csy", ".tsy", ".cpm", ".agt", ".nif", ".loc", ".rsc")
WIDE = re.compile(rb"(?:[A-Za-z0-9_\-\[\]{}.]\x00){2,60}\.\x00(?:[dD]\x00[lL]\x00[lL]|[eE]\x00[xX]\x00[eE])\x00")
NARROW = re.compile(rb"[A-Za-z0-9_\-]{2,60}\.(?:[dD][lL][lL]|[eE][xX][eE])(?![A-Za-z0-9])")
BARE = re.compile(rb"(?<![A-Za-z0-9_\-.\\]\x00)(?:[A-Za-z0-9_\-]\x00){5,60}(?![A-Za-z0-9_\-.]\x00)")
TARGET = re.compile(r"^\s*TARGET\s+([A-Za-z0-9_\-]+)\.exe\b", re.I | re.M)
NOT_PRODUCT = {".git", "test", "tests", "tsrc", "internal", "examples", "testcases", "e32test", "msgtest", "cameraunittest"}
VERSION = re.compile(r"\{[0-9a-fA-F]+\}|\[[0-9a-fA-F]+\]")


def rom_args():
    """The args file of the image built last (a 64-bit build keeps its own next to the 32-bit one's place)."""
    found = [p for p in (os.path.join(BUILD, a) for a in ROM_ARGS) if os.path.isfile(p)]
    return max(found, key=os.path.getmtime) if found else None


def rom_files(args_path):
    """{file name in the ROM, lower case: built file}."""
    out, plain = {}, {}
    for d in ("arm64img", "x64img"):
        d = os.path.join(BUILD, d)
        if os.path.isdir(d):
            plain.update((f.lower(), os.path.join(d, f)) for f in os.listdir(d))
    for line in open(args_path, encoding="utf-8", errors="replace"):
        rom, eq, built = line.strip().strip('"').partition("=")
        if not eq or "\\" not in rom:
            continue
        built = built.strip('"')
        if built.startswith("/build/"):         # the build folder as the toolchain container saw it
            built = os.path.join(BUILD, built[len("/build/"):])
        elif not os.path.isabs(built):          # a plain name of the 64-bit args: in its image folder (p64rom.py --images)
            built = plain.get(built.lower(), built)
        out[rom.replace("/", "\\").rsplit("\\", 1)[1].lower()] = built
    return out


def mentioned(data):
    names = {m.group().decode("utf-16-le") for m in WIDE.finditer(data)} | {m.group().decode("ascii") for m in NARROW.finditer(data)}
    names = {VERSION.sub("", n).lower() for n in names}
    return {n for n in names if not re.search(r"[\[\]{}]", n)}        # "[filename.dll": a pattern in a help text


def source_programs(root):
    """{name without .exe, lower case} of every program a project file (.mmp) below root builds; tests and examples left out."""
    names = set()
    for d, dirs, files in os.walk(root, followlinks=True):
        dirs[:] = [x for x in dirs if x.lower() not in NOT_PRODUCT]
        for f in files:
            if f.lower().endswith(".mmp"):
                with open(os.path.join(d, f), encoding="latin-1") as mmp:
                    names.update(m.group(1).lower() for m in TARGET.finditer(mmp.read()))
    return names


def bare_names(files, programs):
    """{"name.exe": {images}}: programs of the source in no ROM file whose bare name is a text of its own in an image."""
    absent, out = {p for p in programs if p + ".exe" not in files}, collections.defaultdict(set)
    for name, built in files.items():
        if name.endswith(BINARY) and os.path.isfile(built):
            with open(built, "rb") as f:
                for m in BARE.finditer(f.read()):
                    word = m.group().decode("utf-16-le").lower()
                    if word in absent:
                        out[word + ".exe"].add(name)
    return out


def load_banned(dirs=None):
    """({text: reason}, [errors]) from registry/not_in_images.txt of core and of every layer."""
    texts, bad = {}, []
    for d in [os.path.join(CORE, "registry")] + ADAPTATION_REGISTRIES if dirs is None else dirs:
        path = os.path.join(d, "not_in_images.txt")
        if not os.path.isfile(path):
            continue
        for i, line in enumerate(open(path, encoding="utf-8"), 1):
            text, _, reason = line.strip().partition(" ")
            if not text or text.startswith("#"):
                continue
            if not reason.strip() or len(text) < 6:
                bad.append("%s:%d: want '<text of 6 characters or more> <reason>'" % (path, i))
            else:
                texts[text] = reason.strip()
    return texts, bad


def missing(files, banned=()):
    """({missing name: {images}}, number of images read, [images whose file is not there], {banned text: {images}})."""
    miss, count, unread, found = collections.defaultdict(set), 0, [], collections.defaultdict(set)
    for name, built in files.items():
        if not name.endswith(BINARY):
            continue
        if not os.path.isfile(built):
            unread.append(name)
            continue
        count += 1
        with open(built, "rb") as f:
            data = f.read()
        for n in mentioned(data):
            if n not in files:
                miss[n].add(name)
        for t in banned:
            if t.encode("ascii") in data:
                found[t].add(name)
    return miss, count, unread, found


def load_allow(path=ALLOW):
    """({name: reason}, [errors])."""
    reasons, names, bad = set(), {}, []
    for i, line in enumerate(open(path, encoding="utf-8"), 1):
        line = line.rstrip("\n")
        if line.startswith("#reason "):
            reasons.add(line.split()[1])
            continue
        f = line.split("#")[0].split()
        if not f:
            continue
        if len(f) != 2 or f[1] not in reasons:
            bad.append("%s:%d: want '<name> <reason>' with a defined reason: %s" % (os.path.basename(path), i, line))
        elif f[0] != f[0].lower() or f[0] in names:
            bad.append("%s:%d: %s is not in lower case or listed twice" % (os.path.basename(path), i, f[0]))
        else:
            names[f[0]] = f[1]
    return names, bad


def main():
    args = sys.argv[1:]
    cmd = args.pop(0) if args and args[0] in ("report", "check") else "report"
    rom = None
    while args:
        a = args.pop(0)
        if a == "--rom" and args:
            rom = args.pop(0)
        else:
            print(__doc__)
            return 2
    rom = rom or rom_args()
    if not rom:
        print("byname_audit: no ROM args file below %s: build the image first" % BUILD)
        return 1
    files = rom_files(rom)
    banned, bad = load_banned()
    miss, count, unread, found = missing(files, banned)
    for n, images in bare_names(files, source_programs(os.path.join(CORE, "symbian"))).items():
        miss[n] |= images
    allow, more = load_allow()
    bad += more
    for n in list(miss):                        # a 16-bit value in front of a text can read as one more letter (100 = "d")
        if n not in allow and (n[1:] in files or n[1:] in allow):
            for i in miss.pop(n):
                if n[1:] not in files:
                    miss[n[1:]].add(i)
    for t in sorted(found):
        bad.append("%s must not be in an image (%s), but it is in: %s" % (t, banned[t], " ".join(sorted(found[t])[:6])))
    if unread:                                  # the kernel's parts sit in folders of their own; many = the audit looks in the wrong place
        note = "%s: %d images not found: %s" % (rom, len(unread), " ".join(sorted(unread)[:6]))
        if len(unread) * 100 > count:
            bad.append(note)
        else:
            print("byname_audit: " + note)
    if not count:
        bad.append("%s names no image that can be read" % rom)
    if cmd == "report":
        for n in sorted(miss):
            print("%-36s %-10s <- %s" % (n, allow.get(n, "NEW"), " ".join(sorted(miss[n])[:6])))
    new = sorted(n for n in miss if n not in allow)
    for n in new:
        print("byname_audit: %s is in no ROM file, but loaded or named by: %s" % (n, " ".join(sorted(miss[n])[:6])))
    for b in bad:
        print("byname_audit: " + b)
    print("byname_audit: %d images read, %d names not in the ROM, %d of them new, %d of %d forbidden texts found -- %s"
          % (count, len(miss), len(new), len(found), len(banned), "FAILED" if new or bad else "ok"))
    if new:
        print("  add the missing part to the image, or a line to tools/byname.allow with the reason why it may be missing")
    return 1 if cmd == "check" and (new or bad) else 0


if __name__ == "__main__":
    sys.exit(main())

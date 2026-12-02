# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""sw_version.py -- OURS: write Z:\\resource\\versions\\sw.txt for a Phorepoc ROM (X4.59).

SysUtil::GetSWVersion() reads this file (or sysutilsetup's property made from it). apparc keeps its
application list in C:\\private\\10003a3f\\AppsListCache and throws the cache away only when the stored
software version differs from GetSWVersion() -- the firmware-update case. A ROM without sw.txt reports
the same (empty) version forever, so a persistent C: disk kept a stale list across ROM rebuilds and a
newly registered app was "not found" (Messaging as the foreground app). One version per ROM build.

Format as the release's own sample (os.deviceplatformrelease/Version/data/sw.txt): UTF-16LE with a BOM,
fields separated by the two characters backslash + n (not a newline):
    V <version>\\n<dd-mm-yy>\\n<model>\\n(c)<vendor>

    python3 tools/sw_version.py <out sw.txt> [model] [--arch ARCH]
    python3 tools/sw_version.py --retag <sw.txt> --arch ARCH     (a 64-bit ROM: the 32-bit release's file, re-tagged)

--arch puts the image's architecture after the version (*#0000# shows it): arm, x32, arm64 or x64.
"""
import sys
import time

BACKSLASH_N = "\\" + "n"          # the literal two-character separator

# the tag *#0000# shows after the version: the build's ARCH and what it means
ARCH_TAGS = {
    "arm": "arm (ARMv7-A, 32-bit)",
    "x32": "x32 (x86-64, 32-bit pointers)",
    "arm64": "arm64 (ARMv8.0-A, 64-bit)",
    "x64": "x64 (x86-64, 64-bit)",
}


def arch_tag(arch):
    return ARCH_TAGS.get(arch, arch) if arch else ""


def retag(path, arch):
    raw = open(path, "rb").read()
    fields = raw[2:].decode("utf-16-le").split(BACKSLASH_N)
    fields[0] = fields[0].split(" ")[0] + " " + fields[0].split(" ")[1] + (" " + arch_tag(arch) if arch else "")
    with open(path, "wb") as fh:
        fh.write(b"\xff\xfe" + BACKSLASH_N.join(fields).encode("utf-16-le"))
    print(fields[0])
    return 0


def main() -> int:
    args = sys.argv[1:]
    arch = ""
    if "--arch" in args:
        i = args.index("--arch")
        arch = args[i + 1]
        del args[i:i + 2]
    if args and args[0] == "--retag":
        return retag(args[1], arch)
    out = args[0]
    t = time.localtime()
    fields = ["V Phorepoc_" + time.strftime("%Y%m%d_%H%M%S", t) + (" " + arch_tag(arch) if arch else ""),
              time.strftime("%d-%m-%y", t),
              (args[1] if len(args) > 1 else "Phorepoc"),
              "(c)Phorepoc"]
    with open(out, "wb") as fh:
        fh.write(b"\xff\xfe" + BACKSLASH_N.join(fields).encode("utf-16-le"))
    print(fields[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())

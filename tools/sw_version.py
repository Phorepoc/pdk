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
    V <version>\\n<date>\\n<model>\\n(c)<vendor>
(the sample's date is dd-mm-yy; Phorepoc writes ISO YYYY-MM-DD, which only *#0000# shows). <version> = the release
(PHOREPOC_IMAGE_VERSION, e.g. "0.17.11") or "dev" + the build time in the date field for any other build.

    python3 tools/sw_version.py <out sw.txt> [model] [--arch ARCH]
    python3 tools/sw_version.py --retag <sw.txt> --arch ARCH     (a 64-bit ROM: the 32-bit release's file, re-tagged)

--arch puts the image's architecture after the version (*#0000# shows it): arm, x32, arm64 or x64.
"""
import os
import sys
import time

BACKSLASH_N = "\\" + "n"          # the literal two-character separator

# the tag *#0000# shows after the version: the build's ARCH, short. The whole text must fit the Phone app's
# buffer: SysUtil::GetSWVersion fails with KErrTooBig past the caller's descriptor (the engine's
# TMobilePhoneIdentityV1::iRevision, 50 characters, each backslash-n pair counted as one newline) and *#0000# then
# shows nothing (2026-12-10: "V Phorepoc_<date>_<time> arm (ARMv7-A, 32-bit)..." was 78).
ARCH_TAGS = {
    "arm": "arm32",
    "x32": "x32",
    "arm64": "arm64",
    "x64": "x64",
}
KMaxShown = 50                      # RMobilePhone::KPhoneRevisionIdSize


def check(fields):
    """Fit the text to *#0000#'s buffer: an over-long text loses the end of the model line (fields[2]: a dev
    build's date + time with a long board model, e.g. "Phorepoc-x86" on x64, came to 51); only a text that still
    does not fit (the version line itself too long) fails."""
    shown = sum(len(f) for f in fields) + len(fields) - 1
    if shown > KMaxShown and len(fields) > 2:
        fields[2] = fields[2][:max(1, len(fields[2]) - (shown - KMaxShown))]
        shown = sum(len(f) for f in fields) + len(fields) - 1
    if shown > KMaxShown:
        raise SystemExit("sw_version.py: %d characters, *#0000# shows at most %d: %r" % (shown, KMaxShown, fields))


def arch_tag(arch):
    return ARCH_TAGS.get(arch, arch) if arch else ""


def head(arch, t):
    """The version line + the date line. A release (PHOREPOC_IMAGE_VERSION, e.g. v0.17.11) shows its number and
    the date; any other build shows "dev" and the date + time, so each build still differs (apparc's cache key)."""
    rel = os.environ.get("PHOREPOC_IMAGE_VERSION", "").strip().lstrip("vV")
    tag = (" " + arch_tag(arch)) if arch else ""
    if rel:
        return "V " + rel + tag, time.strftime("%Y-%m-%d", t)
    return "V dev" + tag, time.strftime("%Y-%m-%d %H:%M", t)


def retag(path, arch):
    raw = open(path, "rb").read()
    fields = raw[2:].decode("utf-16-le").split(BACKSLASH_N)
    # this image's version + date (the 32-bit release's file carries the 32-bit build's)
    fields[0], fields[1] = head(arch, time.localtime())
    check(fields)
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
    fields = [*head(arch, t),
              (args[1] if len(args) > 1 else "Phorepoc"),
              "(c)Phorepoc"]
    check(fields)
    with open(out, "wb") as fh:
        fh.write(b"\xff\xfe" + BACKSLASH_N.join(fields).encode("utf-16-le"))
    print(fields[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())

# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
r"""p64device -- the 64-bit image's device identity (z:\resource\phorepoc\device.txt).

The 64-bit ROM takes its data files from the released 32-bit image (p64romfiles.sh), and with them that image's
device.txt: arch=x32 (or arm), and the 32-bit release's core= and image=. Catalogue (pheget) reads the file to pick the
packages for this device, so a 64-bit image that said x32 offered 32-bit packages, which its loader cannot run. This
rewrites the extracted copy in place: arch=<P64_ARCH>, core= this build's core (as x32_rom_args.core_version), image=
this release (PHOREPOC_IMAGE_VERSION; left out when unset). Other lines (board=) stay.

    python3 -I tools/p64device.py <extracted data dir> <arm64|x64>
"""
import os
import subprocess
import sys

DEVICE_TXT = ("resource", "phorepoc", "device.txt")


def core_version() -> str:
    """PHOREPOC_CORE_VERSION, else the core checkout's commit time in UTC (YYYY.MM.DD.HHMMSS), else ""."""
    v = os.environ.get("PHOREPOC_CORE_VERSION", "").strip()
    if v:
        return v
    core = os.environ.get("PHOREPOC_CORE", "")
    if not core:
        return ""
    try:
        r = subprocess.run(["git", "-C", core, "log", "-1", "--format=%cd", "--date=format-local:%Y.%m.%d.%H%M%S"],
                           capture_output=True, text=True, env={**os.environ, "TZ": "UTC"}, timeout=30)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def find(data: str):
    """The extracted device.txt (path components matched without case), or None."""
    d = data
    for part in DEVICE_TXT:
        if not os.path.isdir(d):
            return None
        hit = [n for n in os.listdir(d) if n.lower() == part]
        if not hit:
            return None
        d = os.path.join(d, hit[0])
    return d if os.path.isfile(d) else None


def rewrite(text: str, arch: str, core: str, image: str) -> str:
    keep = [l for l in text.splitlines() if l.split("=", 1)[0].strip() not in ("arch", "core", "image") and l.strip()]
    keep.append("arch=" + arch)
    if core:
        keep.append("core=" + core)
    if image:
        keep.append("image=" + image)
    return "\n".join(keep) + "\n"


def main(argv) -> int:
    if len(argv) != 2 or argv[1] not in ("arm64", "x64"):
        sys.exit("usage: p64device.py <extracted data dir> <arm64|x64>")
    path = find(argv[0])
    if not path:
        sys.exit(f"p64device: no resource/phorepoc/device.txt under {argv[0]} (the 32-bit release always has one)")
    with open(path, "rb") as fh:
        old = fh.read().decode("utf-8", "replace")
    new = rewrite(old, argv[1], core_version(), os.environ.get("PHOREPOC_IMAGE_VERSION", "").strip())
    with open(path, "w", newline="\n") as fh:
        fh.write(new)
    print("p64device: " + " ".join(new.split()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

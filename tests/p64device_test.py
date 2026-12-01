# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
#
# Checks the 64-bit device identity rewrite (tools/p64device.py): the 32-bit release's device.txt, extracted with any
# case, gets arch=<arm64|x64> and this build's core= and image=, keeps board=, and a missing file or a 32-bit arch fails.
# Run: python3 pdk/tests/p64device_test.py
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "tools", "p64device.py")


def run(data, arch, **env):
    e = {k: v for k, v in os.environ.items() if k not in ("PHOREPOC_CORE", "PHOREPOC_CORE_VERSION", "PHOREPOC_IMAGE_VERSION")}
    e.update(env)
    return subprocess.run([sys.executable, "-I", TOOL, data, arch], capture_output=True, text=True, env=e)


def main() -> int:
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "Resource", "PHOREPOC")
        os.makedirs(p)
        f = os.path.join(p, "device.txt")
        open(f, "w").write("board=pc\r\narch=x32\r\ncore=2026.11.29.191307\r\nimage=v0.16.5\r\n")
        r = run(d, "x64", PHOREPOC_CORE_VERSION="2026.12.01.050000", PHOREPOC_IMAGE_VERSION="v0.17.0")
        assert r.returncode == 0, r.stderr
        assert open(f, "rb").read() == b"board=pc\narch=x64\ncore=2026.12.01.050000\nimage=v0.17.0\n", open(f, "rb").read()
        # no release version (a variant build): the 32-bit release's image= is dropped, not kept
        open(f, "w").write("board=demo\narch=arm\nimage=v0.16.5\n")
        r = run(d, "arm64", PHOREPOC_CORE_VERSION="1")
        assert r.returncode == 0, r.stderr
        assert open(f).read() == "board=demo\narch=arm64\ncore=1\n", open(f).read()
        assert run(d, "x32").returncode != 0
    with tempfile.TemporaryDirectory() as d:
        r = run(d, "x64")
        assert r.returncode != 0 and "no resource/phorepoc/device.txt" in r.stderr, r.stderr
    print("p64device_test: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())

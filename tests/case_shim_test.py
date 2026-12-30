# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
#
# Checks case_shim.missing (tools/emitter/case_shim.py): a chain of headers, each under another spelling than its file has, is found
# to its end, one a round as a compiler reports them; a name nobody has ends the rounds. Run: python3 pdk/tests/case_shim_test.py
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools", "emitter"))
import case_shim as CS  # noqa: E402


def compile_like(src: str, dirs: list[str]) -> str:
    """The error of a compiler that stops at the first header it does not find; "" when there is none."""
    todo = [src]
    while todo:
        f = todo.pop()
        with open(f, encoding="utf-8") as fh:
            for line in fh:
                name = line.split('"')[1]
                hit = next((p for p in (os.path.join(d, name) for d in dirs) if os.path.isfile(p)), None)
                if not hit:
                    return f"{f}:1:10: fatal error: {name}: No such file or directory\n"
                todo.append(hit)
    return ""


def rounds(top: str, last: str) -> tuple[int, str]:
    inc, shim, src = os.path.join(top, "inc"), os.path.join(top, "shim"), os.path.join(top, "a.cpp")
    os.makedirs(inc)
    names = [f"Header{i}.h" for i in range(12)] + ([last] if last else [])
    for i, n in enumerate(names):
        if n != last:
            with open(os.path.join(inc, n.lower()), "w", encoding="utf-8") as fh:
                fh.write(f'#include "{names[i + 1]}"\n' if i + 1 < len(names) else "")
    with open(src, "w", encoding="utf-8") as fh:
        fh.write(f'#include "{names[0]}"\n')
    n = 0
    for n in range(CS.ROUNDS):
        err = compile_like(src, [shim, inc])
        if not err or not CS.missing(err, src, ["-I", inc], shim, top):
            return n, err
    return n, "no end"


def main() -> int:
    with tempfile.TemporaryDirectory() as t:
        if os.path.exists(os.path.join(t, "A")) or not hasattr(os, "symlink"):
            return 0
        open(os.path.join(t, "case"), "w").close()
        if os.path.exists(os.path.join(t, "CASE")):
            print("case_shim: a file system without case, nothing to check")
            return 0
        assert rounds(os.path.join(t, "all"), "") == (12, "")
        n, err = rounds(os.path.join(t, "one"), "Nobody.h")
        assert n == 12 and "Nobody.h" in err
    print("case_shim: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())

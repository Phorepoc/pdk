# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
#
# The base images of a 64-bit build (hal, efsrv, efile) have no parsed .mmp: lp64link._BaseMmp stands in for one. Checks
# that it has everything the link and pack functions read of an .mmp. Run: python3 pdk/tests/lp64_base_test.py
import ast
import os

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "tools", "emitter", "lp64link.py")
READERS = ("runtime", "_exports", "_pack", "link")


def main() -> int:
    with open(SRC, encoding="utf-8") as fh:
        top = ast.parse(fh.read()).body
    used = {n.attr for f in top if isinstance(f, ast.FunctionDef) and f.name in READERS for n in ast.walk(f)
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "m"}
    base = next(c for c in top if isinstance(c, ast.ClassDef) and c.name == "_BaseMmp")
    has = {n.attr for n in ast.walk(base) if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)}
    has |= {f.name for f in base.body if isinstance(f, ast.FunctionDef)}
    assert "uids" in used and "stack" in used, used
    assert not used - has, f"_BaseMmp lacks {sorted(used - has)}"
    print("lp64_base_test: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

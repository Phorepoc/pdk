# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
#
# Checks the 64-bit export-list freezer (tools/emitter/lp64_def.py): the .def order first, absent slots kept, the
# additions append-only. Run: python3 pdk/tests/lp64_def_test.py
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools", "emitter"))
import lp64_def  # noqa: E402


def main() -> int:
    with tempfile.TemporaryDirectory() as d:
        defp = os.path.join(d, "x.def")
        with open(defp, "w") as fh:
            fh.write("EXPORTS\n\t_Z1av @ 1 NONAME\n\t_Z1bv @ 2 NONAME ABSENT\n\t_Z1cv @ 3 NONAME\n")
        names, extra = lp64_def.freeze(defp, {"_Z1av", "_Z1bv", "_Z1zv", "_Z1yv"})
        assert names == ["_Z1av", "-", "-", "_Z1bv", "_Z1yv", "_Z1zv"], names
        assert extra == ["_Z1bv", "_Z1yv", "_Z1zv"], extra
        # frozen additions keep their ordinals; a retired one leaves '-', a new one is appended
        names2, extra2 = lp64_def.freeze(defp, {"_Z1av", "_Z1zv", "_Z1xv"}, frozen=extra)
        assert names2 == ["_Z1av", "-", "-", "-", "-", "_Z1zv", "_Z1xv"], names2
        # no .def: the additions alone
        names3, _ = lp64_def.freeze(None, {"b", "a"})
        assert names3 == ["a", "b"], names3
    print("lp64_def: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

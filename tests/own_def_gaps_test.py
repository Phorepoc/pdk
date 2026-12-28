# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
#
# Checks own_def_gaps (tools/emitter/euser_def.py): a .def of our own with a misspelt name stops the build, one of the 2010
# sources does not. Run: python3 pdk/tests/own_def_gaps_test.py
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools", "emitter"))
from euser_def import own_def_gaps  # noqa: E402

GAP, ABSENT = ("GAP", 2, "_Z1bv"), ("ABSENT", 3, "_Z1cv")


def main() -> int:
    own, old = "/w/core/os/src/x/x.def", "/w/core/symbian/oss.FCL.sf.mw/x/eabi/xu.def"
    assert own_def_gaps(own, [GAP, ABSENT]) == "x.def names 1 export(s) that no source defines: _Z1bv @ 2"
    assert own_def_gaps(own, [ABSENT]) is None
    assert own_def_gaps("/w/build/osview/src/x/x.def", [GAP])
    assert own_def_gaps(old, [GAP]) is None
    assert own_def_gaps(None, [GAP]) is None
    print("own_def_gaps: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())

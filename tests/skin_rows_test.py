# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""skin_rows_test -- mif_gen.add_text_rows: a short QsnTextColors table is filled up to the button texts, a full one is untouched.

    python3 tests/skin_rows_test.py
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "tools"), os.path.join(HERE, "..", "tools", "emitter")]
import mif_gen  # noqa: E402


def table(n, nl="\r\n"):
    rows = "".join("\tRGB=0x%06x\t// row %d%s" % (i, i, nl) for i in range(n))
    return "A\tB" + nl + "COLORTABLE IID=QsnTextColors" + nl + rows + "END" + nl + "COLORTABLE IID=QsnLineColors" + nl + "\tRGB=0x123456" + nl + "END" + nl


def rows(text, iid="QsnTextColors"):
    return re.findall(r"RGB=0x([0-9a-f]+)", re.search(r"IID=%s\s(.*?)END" % iid, text, re.S).group(1))


for nl in ("\n", "\r\n"):
    out = mif_gen.add_text_rows(table(73, nl))
    r = rows(out)
    assert len(r) == mif_gen.TEXT_ROWS, len(r)
    assert r[:73] == ["%06x" % i for i in range(73)], "the theme's own rows changed"
    assert set(r[73:]) == {"00000c"}, "not the softkey text colour"
    assert rows(out, "QsnLineColors") == ["123456"], "another table changed"
    assert nl == "\r\n" or "\r" not in out
    assert mif_gen.add_text_rows(out) == out, "a second run changed it"
assert mif_gen.add_text_rows(table(85)) == table(85), "a full table changed"
print("skin_rows_test: ok")

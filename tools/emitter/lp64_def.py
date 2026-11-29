# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""lp64_def -- the export list of a 64-bit (LP64) DLL, in its frozen 32-bit ordinal order.

The ordinals 1..N follow the DLL's EABI .def (euser_def.py parses it): a name the 64-bit build defines keeps its
ordinal, anything else (an ABSENT slot, a name whose LP64 mangling differs because an argument is a TUintPtr or a
size_t, an ARM-only helper) is an empty '-' slot. The names the 64-bit build exports beyond the .def follow.

Those additions are frozen too, append-only: a list of earlier additions (one name per line, '-' = a retired slot)
keeps each listed name at its ordinal (a name the build no longer defines leaves '-'), and only new names are
appended, sorted. An export added later therefore never moves another, and importers built earlier stay valid.

The output is p64image.py's export list: one name per line, ordinal = line number.

    lp64_def.py <eabi .def or -> <defined symbols, one per line> <out list> [<frozen additions>]
                (with frozen additions: the full new additions list also goes to <out list>.add)
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from euser_def import parse_def   # noqa: E402


def freeze(def_path: str | None, defined: set[str], frozen: list[str] | None = None) -> tuple[list[str], list[str]]:
    """(the export list, the additions list) -- see the module doc."""
    out, used = [], set()
    if def_path:
        d = parse_def(def_path)
        for o in range(1, d.max_ordinal + 1):
            name = d.by_ordinal.get(o)
            if name in defined and name not in d.absent and name not in used:
                out.append(name)
                used.add(name)
            else:
                out.append("-")
    frozen = frozen or []
    kept = [x if (x in defined and x not in used) else "-" for x in frozen]
    extra = kept + sorted(defined - used - set(frozen))
    return out + extra, extra


def main(argv: list[str]) -> int:
    if len(argv) not in (3, 4):
        print(__doc__)
        return 2
    def_path, syms_path, out_path = argv[:3]
    frozen_path = argv[3] if len(argv) > 3 else None
    defined = {l.strip() for l in open(syms_path) if l.strip()}
    frozen = ([l.strip() for l in open(frozen_path) if l.strip()]
              if frozen_path and os.path.exists(frozen_path) else None)
    names, extra = freeze(None if def_path == "-" else def_path, defined, frozen)
    with open(out_path, "w", newline="\n") as fh:
        fh.write("\n".join(names) + "\n")
    if frozen_path:
        with open(out_path + ".add", "w", newline="\n") as fh:
            fh.write("\n".join(extra) + "\n")
    print(f"{os.path.basename(out_path)}: {len(names) - len(extra)} .def ordinals, {len(extra)} additions")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""romlimits -- the heap and stack limits an EXE gets in a ROM, for the 32-bit (rombuild.py) and the 64-bit (p64rom.py) ROM alike.

An mmp sets EPOCHEAPSIZE for the emulator only (#ifdef WINS: WSERV's 3 MB), a device ROM raises it at rombuild time (iby
HEAPMAX). core/registry/rom_heap.tsv holds Phorepoc's own values (name, heap min, heap max, stack; hex), a layer's
registry/rom_heap.tsv overrides lines of it; every EXE gets max(its own, the table's), and an unlisted EXE's heap max is at
least 2 MB. ROM_HEAP_LIMITS=0 = the image's own values.
"""
import os

_TABLE = None

# The table's stacks are sized for 32-bit frames. A 64-bit frame saves registers of twice the size, so a 64-bit image gets twice the
# table's stack (lp64link.py does the same with an mmp's EPOCSTACKSIZE), up to the kernel's PP::MaxUserThreadStack.
STACK_SCALE_LP64 = 2
STACK_MAX = 0x100000


def table():
    global _TABLE
    if _TABLE is None:
        _TABLE = {}
        core = os.environ.get("PHOREPOC_CORE") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "..", "core")
        # then each layer's own registry/rom_heap.tsv (PHOREPOC_ADAPTATIONS order, a later line wins): a board sizes its
        # limits to its own RAM without changing the defaults the other boards get
        for d in [core] + [a for a in os.environ.get("PHOREPOC_ADAPTATIONS", "").split(":") if a]:
            t = os.path.join(d, "registry", "rom_heap.tsv")
            if not os.path.isfile(t):
                continue
            with open(t, encoding="utf-8") as f:
                for line in f:
                    if line.strip() and not line.startswith("#"):
                        n, a, b, c = line.split()
                        _TABLE[n.lower()] = (int(a, 16), int(b, 16), int(c, 16))
    return _TABLE


def exe_limits(zname, heap_min, heap_max, stack, lp64=False):
    """(heap min, heap max, stack) of the EXE at ROM path zname, from its image's own values."""
    hmin, hmax, stk = heap_min or 0x1000, heap_max or 0x100000, stack or 0x2000
    if os.environ.get("ROM_HEAP_LIMITS", "1") == "0":
        return hmin, hmax, stk
    nmin, nmax, nstk = table().get(zname.replace("/", "\\").split("\\")[-1].lower(), (0, 0x200000, 0))
    if lp64:
        nstk = min(nstk * STACK_SCALE_LP64, STACK_MAX)
    return max(hmin, nmin), max(hmax, nmax), max(stk, nstk)

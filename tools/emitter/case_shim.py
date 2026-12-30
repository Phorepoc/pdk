# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""case_shim -- a component's own headers under the other spellings casefix knows (both builders use it).

On Windows a component's own header wins under any spelling ("UiEvent.h" = stmgesturefw's inc/uievent.h). On Linux
that name misses the component's folders and casefix (-idirafter, last) answers it with another package's header
(WebCore's UIEvent.h). So each header of the source's own folder and the component's include folders (not epoc32 or
casefix) is linked into a shim dir under every other spelling casefix knows, unless that spelling exists exactly on
the include path, where it would have been found anyway. The shim goes on -I ahead of casefix.
"""
from __future__ import annotations

import os
import threading

# A compiler stops at the first header it misses, so one round of `missing` answers one name of a chain of includes: repeat while
# it finds a new one. Where casefix's links lead nowhere (a tree built in a container, used outside it) every name comes this way.
ROUNDS = 200

_CASEFIX_NAMES: dict = {}
_SHIMS: dict = {}


def include_dirs(flags: list[str], base: str) -> list[str]:
    """-I/-iquote dirs of a flag list, in either form ("-I", "x" or "-Ix"), made absolute against base."""
    out = []
    for i, f in enumerate(flags):
        if f in ("-I", "-iquote") and i + 1 < len(flags):
            d = flags[i + 1]
        elif f.startswith("-iquote") and len(f) > 7:
            d = f[7:]
        elif f.startswith("-I") and len(f) > 2:
            d = f[2:]
        else:
            continue
        out.append(os.path.normpath(os.path.join(base, d)))
    return out


def make(src_dir: str, dirs: list[str], shim: str, casefix: str, epoc) -> bool:
    """Fill shim for one include-path configuration (cached per shim). True if the shim has any link. epoc: the
    exported-header tree (a path, or a tuple of them), whose names casefix covers."""
    if shim in _SHIMS:
        return _SHIMS[shim]
    with _LOCK:             # the TUs of one component ask in parallel: the first fills the shim, the others wait
        if shim in _SHIMS:
            return _SHIMS[shim]
        if not _CASEFIX_NAMES and os.path.isdir(casefix):
            for n in os.listdir(casefix):
                _CASEFIX_NAMES.setdefault(n.lower(), []).append(n)
        path = [os.path.normpath(d) for d in [src_dir, *dirs]]
        skip = (*((epoc,) if isinstance(epoc, str) else epoc), casefix)
        own = [d for d in path if not d.startswith(skip) and os.path.isdir(d)]
        made = False
        for d in own:
            for name in sorted(_names(d), key=str.lower):
                for other in _CASEFIX_NAMES.get(name.lower(), ()):
                    if other == name or os.path.lexists(os.path.join(shim, other)):
                        continue
                    if any(other in _names(p) and os.path.exists(os.path.join(p, other)) for p in path):
                        continue
                    os.makedirs(shim, exist_ok=True)
                    try:
                        os.symlink(os.path.join(d, name), os.path.join(shim, other))
                    except FileExistsError:
                        pass
                    made = True
        _SHIMS[shim] = made or os.path.isdir(shim)
        return _SHIMS[shim]


_LOCK = threading.Lock()
_NAMES: dict = {}


def _names(d: str) -> frozenset:
    """The entries of a directory on the include path, listed once per build (sources and headers do not change
    during one)."""
    if d not in _NAMES:
        try:
            _NAMES[d] = frozenset(os.listdir(d))
        except OSError:
            _NAMES[d] = frozenset()
    return _NAMES[d]


_LISTING: dict = {}


def _ci_child(d: str, name: str):
    if d not in _LISTING:
        try:
            _LISTING[d] = {n.lower(): n for n in os.listdir(d)}
        except OSError:
            _LISTING[d] = {}
    real = _LISTING[d].get(name.lower())
    return os.path.join(d, real) if real else None


def _ci_resolve(base: str, rel: str):
    p = base
    for part in [x for x in rel.split("/") if x]:
        if part == "..":
            p = os.path.dirname(p)
            continue
        p = _ci_child(p, part)
        if not p:
            return None
    return p if os.path.isfile(p) else None


_ANSWERED: set = set()


def missing(stderr: str, src: str, flags: list[str], shim: str, base: str) -> bool:
    """Symlink every 'fatal error: X: No such file' that a case-insensitive, slash-agnostic lookup
    finds in the include path into the shim under the exact name requested. True if there is a new one: a name that is
    still missing after its link was made does not count again."""
    import re as _re
    made = False
    for m in _re.finditer(r"^(.*?):\d+:\d+: fatal error: (.+?): (?:No such file or directory|Invalid argument)",
                          stderr, _re.M):
        includer, req = m.group(1), m.group(2)
        if "\\" in req and req.startswith("/"):           # EINVAL reports <include dir>/<requested name>
            req = req[req.rfind("/", 0, req.find("\\")) + 1:]
        dirs = [os.path.dirname(os.path.join(base, includer)), os.path.dirname(os.path.join(base, src))]
        for i, f in enumerate(flags):
            if f in ("-I", "-iquote") and i + 1 < len(flags):
                dirs.append(flags[i + 1])
            elif f.startswith("-iquote") and len(f) > 7:
                dirs.append(f[7:])
            elif f.startswith("-I") and len(f) > 2:
                dirs.append(f[2:])
        if (src, shim, req) in _ANSWERED:
            continue
        rel = req.replace("\\", "/")
        hit = next((h for h in (_ci_resolve(os.path.join(base, d), rel) for d in dirs) if h), None)
        if not hit:
            continue
        link = os.path.join(shim, req)
        os.makedirs(os.path.dirname(link), exist_ok=True)
        try:
            os.symlink(hit, link)
        except FileExistsError:
            pass
        _ANSWERED.add((src, shim, req))
        made = True
    return made

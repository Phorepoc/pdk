# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""paths -- where everything lives, for every tool in tools/emitter (and tools/*.py).

    PDK       the pdk checkout (this repository)
    CORE      the core checkout: the OS and its registry (registry/components*.py, rom_heap.tsv, mif_dirs.txt).
              PHOREPOC_CORE, default <pdk>/../core.  <core>/registry is put on sys.path (import components)
    OS_ROOT   the Phorepoc OS tree: toolchain/ (shims, overlay, kinc, generated, dll_rt ...), src/ (our components),
              the board and port directories.  PHOREPOC_OS_ROOT, default <core>/os.
    ADAPTATIONS   the adaptation checkouts built with it (PHOREPOC_ADAPTATIONS, os.pathsep-separated): each brings an
              os/ tree laid out like core's and a registry/ with its own components. With any, OS_ROOT is a merged
              view BUILD/osview (core's os/ + every adaptation's os/, as symlinks; a path in two layers is an
              error) and their registry dirs are on sys.path (registry/components.py merges them: ADAPTATION_REGISTRIES).
    SYMBIAN   the Symbian source: symbian-2010/<package>/ and symbian-rcl3/<package>/ (fetch.sh puts them in
              <core>/symbian).  PHOREPOC_SYMBIAN
    BUILD     all generated files.  PHOREPOC_BUILD, default <core>/build
    EPOC32_ROOT   BUILD/epoc32: the exported include tree (tools/epoc32_export.py)

Registry paths are relative; resolve() turns one into an absolute path:
    baseline/<x>   -> SYMBIAN/<x>      (the registry still says baseline/symbian-2010/...; also accepts symbian-2010/...)
    thirdparty/<x>, .<x>/ -> BUILD/<x> (prebuilt third-party archives, generated icons ...)
    anything else  -> OS_ROOT/<x>
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PDK = os.path.dirname(os.path.dirname(HERE))
CORE = os.path.abspath(os.environ.get("PHOREPOC_CORE") or os.path.join(PDK, "..", "core"))
REGISTRY = os.path.join(CORE, "registry")
if REGISTRY not in sys.path:
    sys.path.insert(0, REGISTRY)


def _dir(env: str, default: str) -> str:
    return os.path.abspath(os.environ.get(env) or default)


OS_ROOT = _dir("PHOREPOC_OS_ROOT", os.path.join(CORE, "os"))
SYMBIAN = _dir("PHOREPOC_SYMBIAN", os.path.join(CORE, "symbian"))
BUILD = _dir("PHOREPOC_BUILD", os.path.join(CORE, "build"))
EPOC32_ROOT = os.path.join(BUILD, "epoc32")
ADAPTATIONS = [os.path.abspath(a) for a in os.environ.get("PHOREPOC_ADAPTATIONS", "").split(os.pathsep) if a]
# a registry entry's `needs`: the repository it builds against (phebrowser: webengine). --all leaves it out unless that
# checkout is one of the build's adaptations; naming the key still builds it
def has_layer(name: str) -> bool:
    # in the toolchain container each adaptation is mounted as /adapt/N: PHOREPOC_ADAPTATION_NAMES (the host folders' names,
    # same order, set by phe) says which repository it is; otherwise the folder name itself
    names = [n for n in os.environ.get("PHOREPOC_ADAPTATION_NAMES", "").split(":") if n]
    return name in names or any(os.path.basename(a) == name for a in ADAPTATIONS)


def layer_dir(name: str) -> str:
    """The checkout of the repository `name` among this build's adaptations ('' when the build lacks it). A data-only layer (a theme)
    has no os/ or registry/: the tools read its files from here (theme_gen.py, x32_rom_args.py)."""
    names = [n for n in os.environ.get("PHOREPOC_ADAPTATION_NAMES", "").split(":") if n]
    for i, a in enumerate(ADAPTATIONS):
        if (names[i] if i < len(names) else os.path.basename(a)) == name:
            return a
    return ""


def prune_gated(components, img_dirs, keys) -> None:
    """--all: delete the images left in the build tree of the components whose layer this build lacks (needs=) and that
    `keys` does not build. A restored build cache keeps them, and the ROM lists and the stub audit would see them as built.
    An image name a kept key also produces stays."""
    keep = set(keys)
    kept = {c["rom"].lower() for k, c in components.items() if k in keep and "rom" in c} | {k.lower() + e for k in keep for e in (".dll", ".exe")}
    gone = []
    for k, c in components.items():
        if k in keep or not c.get("needs") or has_layer(c["needs"]):
            continue
        for n in ([c["rom"]] if "rom" in c else [k + ".dll", k + ".exe"]):
            if n.lower() in kept:
                continue
            for d in img_dirs:
                hit = False
                for suf in ("", ".meta", ".linkstubs", ".map", ".sym", ".elf"):
                    f = os.path.join(d, n + suf)
                    if os.path.exists(f):
                        os.remove(f)
                        hit = True
                if hit:
                    gone.append(n)
    if gone:
        print(f"pruned {len(gone)} image(s) of components this build's layers leave out: {' '.join(sorted(set(gone)))}")


ADAPTATION_REGISTRIES = [os.path.join(a, "registry") for a in ADAPTATIONS if os.path.isdir(os.path.join(a, "registry"))]
for _r in ADAPTATION_REGISTRIES:
    if _r not in sys.path:
        sys.path.append(_r)


def _osview(layers: list) -> str:
    """BUILD/osview: one tree of symlinks to the files of every layer (core's os/, then each adaptation's os/).
    Rebuilt only when the file lists change; built aside and swapped in, so parallel tools never see half a tree."""
    import hashlib
    files = {}
    for layer in layers:
        # <repo>/.osview-skip: the subtrees of the repository's os/ that are no source layer (a recipe's own inputs:
        # the 64-bit kernel repositories' os/kernel overlays, which kernel.sh lays over the kernel source itself),
        # one path per line relative to os/, '#' comments
        skip = set()
        sf = os.path.join(os.path.dirname(os.path.abspath(layer)), ".osview-skip")
        if os.path.isfile(sf):
            skip = {l.split("#")[0].strip().strip("/") for l in open(sf, encoding="utf-8")} - {""}
        for root, dirs, names in os.walk(layer):
            dirs.sort(key=str.upper); names.sort(key=str.upper)   # NTFS order on every file system (see epoc32_export.py)
            dirs[:] = [d for d in dirs if d != ".git"
                       and os.path.relpath(os.path.join(root, d), layer).replace(os.sep, "/") not in skip]
            for n in names:
                p = os.path.join(root, n)
                rel = os.path.relpath(p, layer)
                if rel in files:
                    raise SystemExit(f"paths: {rel} is in two layers: {files[rel]} and {p}")
                files[rel] = p
    view = os.path.join(BUILD, "osview")
    stamp = hashlib.sha1("\n".join(f"{k}\t{v}" for k, v in sorted(files.items())).encode()).hexdigest()
    try:
        if open(os.path.join(view, ".osview")).read() == stamp:
            return view
    except OSError:
        pass
    tmp = f"{view}.{os.getpid()}"
    for rel, p in files.items():
        os.makedirs(os.path.dirname(os.path.join(tmp, rel)), exist_ok=True)
        os.symlink(p, os.path.join(tmp, rel))
    with open(os.path.join(tmp, ".osview"), "w") as f:
        f.write(stamp)
    old = f"{view}.old.{os.getpid()}"
    if os.path.isdir(view):
        os.rename(view, old)
    os.rename(tmp, view)
    if os.path.isdir(old):
        import shutil
        shutil.rmtree(old, ignore_errors=True)
    return view


if ADAPTATIONS:
    OS_ROOT = _osview([OS_ROOT] + [os.path.join(a, "os") for a in ADAPTATIONS if os.path.isdir(os.path.join(a, "os"))])


def prefix_maps() -> list:
    """-fmacro-prefix-map flags: __FILE__ (panic file names, asserts) the same whatever the checkout or mount points,
    so builds from different machines compare byte for byte. GCC tries the LAST map first: the general ones go
    first (BUILD before the osview inside it)."""
    layers = [os.path.join(a, "os") for a in ADAPTATIONS] + [_dir("PHOREPOC_OS_ROOT", os.path.join(CORE, "os")), OS_ROOT]
    maps = [(SYMBIAN, ""), (BUILD, "build/")] + [(d, "os/") for d in layers]
    return [f"-fmacro-prefix-map={d}/={to}" for d, to in maps]


def resolve(rel: str) -> str:
    if os.path.isabs(rel):
        return rel
    rel = rel.replace("\\", "/")
    if rel.startswith("baseline/"):
        return os.path.join(SYMBIAN, rel[len("baseline/"):])
    if rel.startswith(("thirdparty/", ".")):
        return os.path.join(BUILD, rel.lstrip("."))
    return os.path.join(OS_ROOT, rel)


if __name__ == "__main__":
    print(OS_ROOT)      # shell scripts: OS_ROOT="$(python3 tools/emitter/paths.py)" (the merged view with adaptations)

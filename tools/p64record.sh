#!/bin/bash
# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
#
# p64record.sh -- the build record of a 64-bit ROM: the same resource\versions\build.txt that make_phorepoc_rom.sh
# writes for a 32-bit ROM ("PHOREPOC-BUILD v1", board, date, one "repo <name> <commit>" line per repository, END), so
# PhoneLab can check the image's base against the board's public pins.
#
#   p64record.sh OUT BOARD [CHECKOUT...]
#
# Each CHECKOUT is a git checkout of the build (pdk, core, the adaptations): its origin's name, its HEAD, and "+dirty"
# plus a diff hash and the changed files when it has uncommitted changes. PHOREPOC_RECORD_REPOS names a file of
# further "repo <name> <commit>" lines: the repositories whose prebuilt images the ROM takes (the 64-bit userland and
# the feature layers), at the commits they were built from.
set -euo pipefail
out=$1 board=$2
shift 2
{
  echo "PHOREPOC-BUILD v1"
  echo "board $board"
  [ -z "${P64_ARCH:-}" ] || echo "arch $P64_ARCH"
  echo "date $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  seen=" "
  for d in "$@"; do
    [ -d "$d" ] || continue
    if ! command -v git >/dev/null 2>&1; then	# (a toolchain image without git: HEAD from .git; changes unchecked)
      [ -f "$d/.git/HEAD" ] || continue
      h=$(cat "$d/.git/HEAD")
      case "$h" in ref:\ *)
        r=${h#ref: }
        h=$(cat "$d/.git/$r" 2>/dev/null || awk -v r="$r" '$2==r{print $1}' "$d/.git/packed-refs" 2>/dev/null) ;;
      esac
      name=$(sed -n 's#^[[:space:]]*url = ##p' "$d/.git/config" 2>/dev/null | head -1 | sed 's#\.git$##; s#.*[/:]##')
      name=${name:-$(basename "$(cd "$d" && pwd -P)")}
      seen="$seen$name "
      echo "repo $name $h"
      echo "diff $name unchecked"
      continue
    fi
    g() { git -c safe.directory='*' -C "$d" "$@"; }
    g rev-parse --is-inside-work-tree >/dev/null 2>&1 || continue
    # (no origin -- CI's checkouts are `git init` + a fetch: git exits 2, which pipefail would make fatal; the
    # folder's name stands in)
    name=$( { g remote get-url origin 2>/dev/null || true; } | sed 's#\.git$##; s#.*[/:]##')
    name=${name:-$(basename "$(cd "$d" && pwd -P)")}
    seen="$seen$name "
    # a board's 64-bit build copies its committed board-<arch>.conf over board.conf, the file phe reads: not a change
    skip=.
    for c in $(g ls-tree --name-only HEAD | grep '^board-.*\.conf$'); do
      [ "$(g hash-object "$d/board.conf" 2>/dev/null)" != "$(g rev-parse "HEAD:$c")" ] || skip=':!board.conf'
    done
    dirty=
    [ -z "$(g status --porcelain --untracked-files=no -- "$skip" 2>/dev/null)" ] || dirty=+dirty
    echo "repo $name $(g rev-parse HEAD)$dirty"
    if [ -n "$dirty" ]; then
      echo "diff $name $(g diff HEAD -- "$skip" 2>/dev/null | sha256sum | cut -c1-12)"
      g diff HEAD --name-only -- "$skip" 2>/dev/null | head -40 | sed "s#^#changed $name #"
    fi
  done
  if [ -n "${PHOREPOC_RECORD_REPOS:-}" ]; then
    while read -r kw name commit _; do
      [ "$kw" = repo ] || continue
      case "$seen" in *" $name "*) continue ;; esac	# a checkout of the build wins over a listed commit
      seen="$seen$name "
      echo "repo $name $commit"
    done < "$PHOREPOC_RECORD_REPOS"
  fi
  echo "END"
} > "$out"
grep -q '^repo ' "$out" || echo "warning: the build record lists no repositories (PhoneLab will refuse the image)" >&2

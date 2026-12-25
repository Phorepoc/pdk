#!/bin/bash
# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
#
# p64romfiles.sh -- a 64-bit ROM file list (PORF, p64rom.py) in one step, for a board recipe:
#   1. the released 32-bit image's ROM (romls.py --extract): its file list and its data files
#   2. this build's record (p64record.sh) in place of the release's resource\versions\build.txt
#   3. the args (p64args.py: slot renames, NGA twins with P64_NGA=1)
#   4. p64rom.py with the 64-bit images and the architecture's omit list (p64omit/<arch>.omit)
#
#   p64romfiles.sh OUT.bin
#
# Environment:
#   P64_RELEASE       the released 32-bit image (a board's update .img or a PC ISO / phorepoc.elf)   (required)
#   P64_IMAGES        the 64-bit image directory (the 64-bit component build's <arch>img)          (required)
#   P64_ARCH          arm64 | x64                                                                   (required)
#   P64_BOARD         the board's name in the record                                                (required)
#   P64_NGA=1         the board's ROM is NGA
#   P64_PLUGINS       the 64-bit build's ECOM registrations (a classic ROM's 2001b70b.rsc)
#   P64_CHECKOUTS     the build's git checkouts, ':'-separated (pdk, core, the adaptations)
#   PHOREPOC_RECORD_REPOS   further "repo <name> <commit>" lines (p64record.sh)
#   P64_ROM_ARGS      further p64rom.py arguments (--builtin-device ...)
#   P64_EXTRA_ARGS    further args files (':'-separated, the same option/value lines), appended to the ROM's:
#                     files of other repositories' prepare recipes (SoP64: <build>/sop64/rom.args, the 32-bit DLLs)
#   P64_WORK          the work directory (default: OUT.bin's directory + /p64work)
set -euo pipefail
# a failing step names itself (a tool that exits without a message would otherwise leave only the exit status)
trap 'echo "p64romfiles: line $LINENO: \"$BASH_COMMAND\" failed (exit $?)" >&2' ERR
OUT=${1:?p64romfiles.sh OUT.bin}
T="$(cd "$(dirname "$0")" && pwd)"
: "${P64_RELEASE:?}" "${P64_IMAGES:?}" "${P64_ARCH:?}" "${P64_BOARD:?}"
W="${P64_WORK:-$(dirname "$OUT")/p64work}"
rm -rf "$W"; mkdir -p "$W/data"; rm -f "$OUT"
python3 -I "$T/romls.py" "$P64_RELEASE" --extract "$W/data" --match '.*' --names "$W/names.args" > "$W/release.lst"
[ -s "$W/release.lst" ] || { echo "p64romfiles: no ROM found in $P64_RELEASE" >&2; exit 1; }
# the device identity says this image's architecture, core and release, not the 32-bit release's (Catalogue reads it)
python3 -I "$T/p64device.py" "$W/data" "$P64_ARCH"
# the version *#0000# shows names this image's architecture, not the 32-bit release's
for sw in "$W"/data/resource/versions/sw.txt "$W"/data/RESOURCE/VERSIONS/SW.TXT; do
  [ -f "$sw" ] && python3 -I "$T/sw_version.py" --retag "$sw" --arch "$P64_ARCH" >/dev/null
done
IFS=: read -r -a CO <<< "${P64_CHECKOUTS:-}"
# every layer of the build is in the record, as in the 32-bit image's (the phone's image gate compares the record with
# the board's lock): the board recipe names the kernel side, PHOREPOC_ADAPTATIONS holds the rest
IFS=: read -r -a AD <<< "${PHOREPOC_ADAPTATIONS:-}"
for a in "${AD[@]}"; do
  [ -n "$a" ] || continue
  dup=0; for c in "${CO[@]}"; do [ "$(cd "$c" 2>/dev/null && pwd -P)" = "$(cd "$a" 2>/dev/null && pwd -P)" ] && dup=1; done
  [ "$dup" = 1 ] || CO+=("$a")
done
bash "$T/p64record.sh" "$W/build.txt" "$P64_BOARD" "${CO[@]}"
python3 "$T/p64args.py" "$W/release.lst" "$W/data" "$W/rom.args" --case "$W/names.args" --record "$W/build.txt" --devices "$W/devices.txt" \
  $([ "${P64_NGA:-0}" = 1 ] && echo --nga) ${P64_PLUGINS:+--plugins "$P64_PLUGINS"}
# the release's built-in devices, by the ids make_phorepoc_rom.sh gives them (the kernel's board hook supplies each
# factory; surfacemanagerdriver.ldd only in an NGA ROM)
DEV=()
while read -r d; do
  [ -n "$d" ] || continue
  if grep -qixF "${d##*\\}" "$T/p64omit/$P64_ARCH.omit"; then echo "p64romfiles: built-in device $d left out (omit list)"; continue; fi
  leaf=${d##*\\}
  case "${leaf,,}" in
    enet.ldd) id=ldd:1 ;; ethernet.pdd) id=pdd:2 ;; esoundsc.ldd) id=ldd:3 ;; soundsc.pdd) id=pdd:4 ;;
    ecamerasc.ldd) id=ldd:5 ;; camerasc.pdd) id=pdd:6 ;; sgdevice.ldd) id=ldd:7 ;; pipelib.ldd) id=ldd:8 ;;
    surfacemanagerdriver.ldd) id=ldd:9 ;;
    *) echo "p64romfiles: built-in device $d has no id" >&2; exit 1 ;;
  esac
  DEV+=(--builtin-device "$d=$id")
done < "$W/devices.txt"
IFS=: read -r -a EXTRA <<< "${P64_EXTRA_ARGS:-}"
for x in "${EXTRA[@]}"; do
  [ -n "$x" ] || continue
  [ -f "$x" ] || { echo "p64romfiles: P64_EXTRA_ARGS: no $x" >&2; exit 1; }
  cat "$x" >> "$W/rom.args"; echo "p64romfiles: + $(grep -c -- "^--" "$x") entries from $x"
done
# shellcheck disable=SC2086
python3 "$T/p64rom.py" "$W/rom.args" "$OUT" --images "$P64_IMAGES" --omit "$T/p64omit/$P64_ARCH.omit" \
  --list "$W/rom.lst" "${DEV[@]}" ${P64_ROM_ARGS:-} | grep -v ' omitted' || true
[ -s "$OUT" ] || { echo "p64romfiles: no ROM file list written" >&2; exit 1; }

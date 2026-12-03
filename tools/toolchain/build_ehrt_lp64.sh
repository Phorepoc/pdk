#!/usr/bin/env bash
# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

# build_ehrt_lp64.sh -- inside the toolchain container: the C++ exception runtime archives of a 64-bit (LP64) build,
# built from the compiler's own GCC source in the images' code model.
#
#   build_ehrt_lp64.sh <arch> <out dir>          arch = arm64 | x64 | i686
#
# i686 (32-bit IA-32): the distribution's 32-bit libsupc++.a is PIC (GOT-relative: R_386_GOTPC/GOTOFF), which an E32Image
# has no GOT for; the same source built -fno-pic (no large model on IA-32: every data reference is already absolute).
#
# pheeh.dll (core os/src/pheeh) is the process's one unwinder: libgcc_eh + the ABI half of libsupc++. The distribution's
# prebuilt libgcc_eh.a / libsupc++.a are small-model: their hidden statics (the emergency exception pool, the DWARF
# register-size table, the frame registry) are reached PC-relatively, i.e. at the image's LINK distance -- in a 64-bit
# image that is the read-only copy of the initial data (p64ldr.inl), not the DLL data run address, so pheeh's first
# static write is a permission fault. Built here with -fno-pic -mcmodel=large, as every other 64-bit image
# (build_mmp_x32.py ARCHES), every data reference is an absolute word the loader relocates.
#   libgcc_eh.a  = libgcc/unwind-dw2.c, unwind-dw2-fde-dip.c, unwind-c.c (the compiler's configured target headers
#                  from its plugin-dev package; -fbuilding-libgcc predefines the __LIBGCC_* macros)
#   libsupc++.a  = libstdc++-v3/libsupc++/*.cc
# The source is the compiler's exact version (the distribution's gcc-<major>-source package). Missing packages are
# installed (the container runs as root). Output: <out>/libgcc_eh.a, <out>/libsupc++.a; build_mmp_x32.py builds them
# once per build tree for a component's x32_sys_archives on a 64-bit build.
set -euo pipefail
ARCH=${1:?arm64 or x64}
OUT=${2:?the output directory}
case "$ARCH" in
  arm64) TC=aarch64-linux-gnu-; M="-mcpu=cortex-a53 -mno-outline-atomics"; PLUGIN_PKG=plugin-dev-aarch64-linux-gnu ;;
  x64)   TC=; M="-m64 -mno-red-zone"; PLUGIN_PKG=plugin-dev ;;
  i686)  TC=; M="-m32 -march=i686"; PLUGIN_PKG=plugin-dev ;;
  *) echo "build_ehrt_lp64: unknown architecture $ARCH" >&2; exit 1 ;;
esac
MAJOR=$(${TC}gcc -dumpversion | cut -d. -f1)
export DEBIAN_FRONTEND=noninteractive
P=$(${TC}gcc -print-file-name=plugin)/include
need=""
ls /usr/src/gcc-$MAJOR/gcc-*.tar.* >/dev/null 2>&1 || need="$need gcc-$MAJOR-source"
[ -f "$P/tm.h" ] || need="$need gcc-$MAJOR-$PLUGIN_PKG"
if [ -n "$need" ]; then
  apt-get update -qq >/dev/null && apt-get install -y -qq --no-install-recommends $need xz-utils >/dev/null
fi
TAR=$(ls /usr/src/gcc-$MAJOR/gcc-*.tar.* | head -1)
SRC="$OUT/src"
rm -rf "$SRC" "$OUT/inc" "$OUT/o" "$OUT/supc"
mkdir -p "$SRC" "$OUT/inc" "$OUT/o" "$OUT/supc"
top=$( (tar tf "$TAR" 2>/dev/null || true) | head -1 | cut -d/ -f1)   # (tar ends on SIGPIPE once head has its line)
tar xf "$TAR" -C "$SRC" "$top/libgcc" "$top/libstdc++-v3/libsupc++" "$top/include" "$top/gcc"
S="$SRC/$top"
# the generated configuration headers libgcc's own build would make: tconfig.h (the target side of auto-host.h), the
# rest empty; md-unwind-support.h = AArch64's return-address state (aarch64-unwind.h) -- no Linux signal-frame unwinding
printf '#ifndef PHE_TCONFIG_H\n#define PHE_TCONFIG_H\n#ifndef USED_FOR_TARGET\n#define USED_FOR_TARGET\n#endif\n#include "auto-host.h"\n#endif\n' > "$OUT/inc/tconfig.h"
: > "$OUT/inc/auto-target.h"; : > "$OUT/inc/libgcc_tm.h"
if [ "$ARCH" = arm64 ]; then
  printf '#include "aarch64-unwind.h"\n' > "$OUT/inc/md-unwind-support.h"; CFG="$S/libgcc/config/aarch64"
else
  : > "$OUT/inc/md-unwind-support.h"; CFG="$S/libgcc/config/i386"
fi
cp "$S/libgcc/gthr-posix.h" "$OUT/inc/gthr-default.h"
# libsupc++'s SystemTap probes (unwind-cxx.h, when the compiler's libstdc++ was configured with <sys/sdt.h>, as x86-64
# hosts are): no probes on Symbian, so the macro is empty
mkdir -p "$OUT/inc/sys"
printf '#ifndef PHE_SDT_H\n#define PHE_SDT_H\n#define STAP_PROBE2(provider, name, arg1, arg2) do { } while (0)\n#endif\n' > "$OUT/inc/sys/sdt.h"
F="-O2 -fno-pic -mcmodel=large $M -fno-stack-protector -fexceptions"
# (i686: the host's <asm/...> headers live under the amd64 multiarch dir; a -m32 build without gcc-multilib misses them)
[ "$ARCH" = i686 ] && F="-O2 -fno-pic $M -fno-stack-protector -fexceptions -idirafter /usr/include/x86_64-linux-gnu"
for f in unwind-dw2 unwind-dw2-fde-dip unwind-c; do
  ${TC}gcc -c $F -fbuilding-libgcc -DIN_LIBGCC2 -DIN_GCC -DHAVE_CC_TLS -I "$OUT/inc" -I "$S/libgcc" -I "$CFG" -I "$P" \
    -I "$S/include" "$S/libgcc/$f.c" -o "$OUT/o/$f.o"
done
for f in "$S"/libstdc++-v3/libsupc++/*.cc; do
  ${TC}g++ -c $F -std=gnu++17 -frtti -I "$S/libstdc++-v3/libsupc++" -I "$S/libgcc" -I "$OUT/inc" \
    "$f" -o "$OUT/supc/$(basename "$f" .cc).o"
done
rm -f "$OUT/libgcc_eh.a" "$OUT/libsupc++.a"
${TC}ar rcs "$OUT/libgcc_eh.a" "$OUT"/o/*.o
${TC}ar rcs "$OUT/libsupc++.a" "$OUT"/supc/*.o
# the point of it: no PC-relative reference to anything but code (a page-relative adrp on AArch64, a non-PLT PC32 on x86)
if [ "$ARCH" = arm64 ]; then pat=ADR_PREL_PG_HI21; elif [ "$ARCH" = i686 ]; then pat='R_386_GOT'; else pat='R_X86_64_PC32$|R_X86_64_GOTPC'; fi
bad=$(${TC}objdump -r "$OUT/libgcc_eh.a" "$OUT/libsupc++.a" | awk -v p="$pat" '$2 ~ p { sub(/[+-].*/, "", $3); if ($3 !~ /^\.text/) print $3 }' | sort -u)
[ -z "$bad" ] || { echo "build_ehrt_lp64: PC-relative data references left: $bad" >&2; exit 1; }
rm -rf "$SRC"
echo "build_ehrt_lp64 $ARCH: $(ls "$OUT"/o/*.o | wc -l) unwinder + $(ls "$OUT"/supc/*.o | wc -l) libsupc++ objects (GCC $MAJOR, non-PIC)"

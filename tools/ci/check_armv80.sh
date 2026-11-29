#!/bin/sh
# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
#
# check_armv80.sh DIR... -- the ISA gate of the arm64 build: fails when any arm64 image's ELF (DIR/*.elf, the files
# the 64-bit back end links before it packs an image) carries an instruction newer than ARMv8.0-A. The arm64 builds
# target ARMv8.0-A (build_mmp_x32.py ARMV8A: -mcpu=cortex-a53 -mno-outline-atomics), which a Cortex-A53 runs; an LSE
# atomic (ARMv8.1), LDAPR (ARMv8.3) or a dot product (ARMv8.2) traps there as an undefined instruction. The compiler
# does not emit them with those options; the gate catches inline assembler, prebuilt archives and a flag that creeps
# back. Needs aarch64-linux-gnu-objdump (the toolchain's arm image).
set -u
re='[[:space:]](ldadd|ldclr|ldeor|ldset|ldsmax|ldsmin|ldumax|ldumin|stadd|stclr|steor|stset|stsmax|stsmin|stumax|stumin|swp|cas|casp|ldapr|ldaprb|ldaprh|ldapur|sdot|udot|fmlal|fmlsl)[a-z]*[[:space:]]'
bad=0; n=0
for d in "$@"; do
	for e in "$d"/*.elf; do
		[ -f "$e" ] || continue
		n=$((n + 1))
		c=$(aarch64-linux-gnu-objdump -d --no-show-raw-insn "$e" 2>/dev/null | grep -cE "$re")
		if [ "$c" -gt 0 ]; then
			bad=$((bad + 1))
			echo "ARMv8.0 gate: $(basename "$e" .elf): $c instruction(s) newer than ARMv8.0-A"
			aarch64-linux-gnu-objdump -d --no-show-raw-insn "$e" 2>/dev/null | grep -E "$re" | head -n 3
		fi
	done
done
echo "check_armv80: $n images, $bad with instructions newer than ARMv8.0-A"
[ "$n" -gt 0 ] || { echo "check_armv80: no arm64 images in $*"; exit 1; }
[ "$bad" = 0 ]

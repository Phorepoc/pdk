/* Copyright The Phorepoc Authors
   SPDX-License-Identifier: AGPL-3.0-only WITH LicenseRef-Phorepoc-Build-Output-Exception-1.0 */

/* spike_device.ld -- spike.ld for the DEVICE euser (build_euser_device.py), with its unwind tables kept the way
 * mmp_dll_device.ld keeps a device DLL's: .ARM.extab inside .text, .ARM.exidx in its own output section right after
 * it (elf.extract folds it into the code bytes) and toolchain/dll_rt/device_excdesc.s pointing at them through the
 * header's iExceptionDescriptor. euser is compiled -fno-exceptions (setjmp TRAP) but -funwind-tables: a third-party
 * C++ throw whose path crosses a euser frame (CIdle::RunL, CActiveScheduler) must be able to unwind through it --
 * without tables Angry Birds 1.6.3's throw from its CIdle callback found no handler (USER-EXEC 3). */
ENTRY(spike_value)
SECTIONS {
  . = 0x8000;
  .text : {
    __symbian_ro_base = .;
    *(.text) *(.text.*) *(.rodata) *(.rodata.*)
    KEEP(*(.rodata.symbian_exception_descriptor))
    *(.ARM.extab) *(.ARM.extab.*)
  }
  . = ALIGN(4);
  .ARM.exidx : {
    __exidx_start = .;
    *(.ARM.exidx) *(.ARM.exidx.*)
    __exidx_end = .;
    LONG(0)   /* keeps __exidx_end (= the RO limit) strictly inside the code range */
  }
  . = ALIGN(4);
  .data : { *(.data) *(.data.*) }
  .bss  : { *(.bss) *(.bss.*) *(COMMON) }
  /DISCARD/ : { *(.ARM.attributes) *(.comment) *(.note*) }
}

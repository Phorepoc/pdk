/* Copyright The Phorepoc Authors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * lp64_init.ld -- added to GNU ld's own -shared script for the 64-bit (LP64) images: that script defines no
 * __init_array_start / __init_array_end (nor the .fini_array pair), and every 64-bit EXE and DLL (all linked -shared,
 * p64image.py) runs its static constructors from them (the runtime's DLL and EXE entry points); an EXE runs its static
 * destructors from the .fini_array pair when its main thread exits. */
SECTIONS
{
  .init_array :
  {
    PROVIDE_HIDDEN (__init_array_start = .);
    KEEP (*(SORT_BY_INIT_PRIORITY(.init_array.*) SORT_BY_INIT_PRIORITY(.ctors.*)))
    KEEP (*(.init_array .ctors))
    PROVIDE_HIDDEN (__init_array_end = .);
  }
  .fini_array :
  {
    PROVIDE_HIDDEN (__fini_array_start = .);
    KEEP (*(SORT_BY_INIT_PRIORITY(.fini_array.*) SORT_BY_INIT_PRIORITY(.dtors.*)))
    KEEP (*(.fini_array .dtors))
    PROVIDE_HIDDEN (__fini_array_end = .);
  }
}
INSERT AFTER .preinit_array;

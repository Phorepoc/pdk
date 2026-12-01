/* Copyright The Phorepoc Authors
 * SPDX-License-Identifier: AGPL-3.0-only
 *
 * lp64_image.ld -- the layout of a 64-bit (LP64) image's ELF (lp64link.py; both arm64 and x64), for p64image.py.
 *
 * p64image takes the first PT_LOAD (RX, at 0) as the image's code section and the second (RW) as its data. The
 * linker's default -shared layout opens the RX load with the ELF header, the program headers and the dynamic linking
 * tables (.hash, .dynsym, .dynstr, .rela.dyn, .rela.plt): none of them is read at run time (the image's imports,
 * exports and relocations are its own tables, made from them at build time), yet they were nearly half of every
 * image's code section. Here the RX load holds only what runs (.plt, .text, .rodata, the unwind tables), the RW
 * load the statics, and a third, read-only load after them holds the dynamic tables (the headers load nowhere): in the ELF,
 * where p64image reads them, and not in the image.
 */
PHDRS
{
  text PT_LOAD FLAGS(5);
  data PT_LOAD FLAGS(6);
  dyn PT_LOAD FLAGS(4);
  dynamic PT_DYNAMIC FLAGS(6);
  eh PT_GNU_EH_FRAME FLAGS(4);
}
SECTIONS
{
  . = 0;
  /* nothing lives at link address 0: a pointer whose link-time value is 0 is a NULL pointer (p64image relocates it
     never), so the first code address must not be one (it was the ELF header before) */
  .phe_null : { QUAD(0) QUAD(0) } :text
  .plt : { *(.plt) *(.iplt) } :text
  .text : { *(.text.unlikely .text.*_unlikely .text.unlikely.*) *(.text.hot .text.hot.*) *(.text .stub .text.* .gnu.linkonce.t.*) } :text
  .rodata : { *(.rodata .rodata.* .gnu.linkonce.r.*) *(.rodata1) } :text
  .eh_frame_hdr : { *(.eh_frame_hdr) } :text :eh
  .eh_frame : { KEEP(*(.eh_frame)) *(.eh_frame.*) } :text
  .gcc_except_table : { *(.gcc_except_table .gcc_except_table.*) } :text
  . = ALIGN(4096);
  .data.rel.ro : { *(.data.rel.ro.local* .gnu.linkonce.d.rel.ro.local.*) *(.data.rel.ro .data.rel.ro.* .gnu.linkonce.d.rel.ro.*) } :data
  /* every 64-bit EXE and DLL runs its static constructors from the __init_array pair (the runtime's entry points);
     an EXE runs its static destructors from the __fini_array pair when its main thread exits */
  .init_array : { PROVIDE_HIDDEN(__init_array_start = .); KEEP(*(SORT_BY_INIT_PRIORITY(.init_array.*) SORT_BY_INIT_PRIORITY(.ctors.*))) KEEP(*(.init_array .ctors)) PROVIDE_HIDDEN(__init_array_end = .); } :data
  .fini_array : { PROVIDE_HIDDEN(__fini_array_start = .); KEEP(*(SORT_BY_INIT_PRIORITY(.fini_array.*) SORT_BY_INIT_PRIORITY(.dtors.*))) KEEP(*(.fini_array .dtors)) PROVIDE_HIDDEN(__fini_array_end = .); } :data
  .dynamic : { *(.dynamic) } :data :dynamic
  .got : { *(.got) *(.igot) } :data
  .got.plt : { *(.got.plt) *(.igot.plt) } :data
  .data : { *(.data .data.* .gnu.linkonce.d.*) *(.tm_clone_table) } :data
  .bss : { *(.dynbss) *(.bss .bss.* .gnu.linkonce.b.*) *(COMMON) } :data
  . = ALIGN(4096);
  .note.gnu.build-id : { *(.note.gnu.build-id) } :dyn
  .hash : { *(.hash) } :dyn
  .gnu.hash : { *(.gnu.hash) } :dyn
  .dynsym : { *(.dynsym) } :dyn
  .dynstr : { *(.dynstr) } :dyn
  .gnu.version : { *(.gnu.version) } :dyn
  .gnu.version_d : { *(.gnu.version_d) } :dyn
  .gnu.version_r : { *(.gnu.version_r) } :dyn
  .rela.dyn : { *(.rela.init) *(.rela.text .rela.text.* .rela.gnu.linkonce.t.*) *(.rela.rodata .rela.rodata.*) *(.rela.data.rel.ro .rela.data.rel.ro.*) *(.rela.got) *(.rela.data .rela.data.*) *(.rela.bss .rela.bss.*) *(.rela.ifunc) *(.rela.init_array) *(.rela.fini_array) *(.rela.dyn) } :dyn
  .rela.plt : { *(.rela.plt) *(.rela.iplt) } :dyn
  .comment 0 : { *(.comment) }
  /DISCARD/ : { *(.note.GNU-stack) *(.gnu_debuglink) *(.gnu.lto_*) }
}

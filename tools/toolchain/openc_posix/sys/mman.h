/* Copyright The Phorepoc Authors
 * SPDX-License-Identifier: AGPL-3.0-only WITH LicenseRef-Phorepoc-Build-Output-Exception-1.0 */

/* sys/mman.h -- OURS (Phorepoc): in 64-bit programs mmap() also gives memory that belongs to no file. */
#ifndef PH_SYS_MMAN_H
#define PH_SYS_MMAN_H
#include_next <sys/mman.h>
#ifdef __LP64__
#define MAP_ANON	0x0020
#define MAP_ANONYMOUS	MAP_ANON
#define MAP_JIT		0x0800		/* code will be written there, whatever the first protection is */
#define MADV_NORMAL	0
#define MADV_RANDOM	1
#define MADV_SEQUENTIAL	2
#define MADV_WILLNEED	3
#define MADV_DONTNEED	4		/* the contents are gone: zeros */
#define MADV_FREE	8
#ifdef __cplusplus
extern "C" {
#endif
IMPORT_C int madvise(void *, size_t, int);
IMPORT_C int mlock(const void *, size_t);
IMPORT_C int munlock(const void *, size_t);
#ifdef __cplusplus
}
#endif
#endif
#endif

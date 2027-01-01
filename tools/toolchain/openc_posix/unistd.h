/* Copyright The Phorepoc Authors
 * SPDX-License-Identifier: AGPL-3.0-only WITH LicenseRef-Phorepoc-Build-Output-Exception-1.0 */

/* unistd.h -- OURS (Phorepoc): in 64-bit programs sysconf() knows the size of the RAM. */
#ifndef PH_OPENC_UNISTD_H
#define PH_OPENC_UNISTD_H
#include_next <unistd.h>
#if defined(__LP64__) && !defined(_SC_PHYS_PAGES)
#define _SC_PHYS_PAGES	121
#endif
#ifdef __LP64__				/* clock_gettime(CLOCK_MONOTONIC) works, although the header says no */
#undef _POSIX_MONOTONIC_CLOCK
#define _POSIX_MONOTONIC_CLOCK 200112L
#endif
#endif

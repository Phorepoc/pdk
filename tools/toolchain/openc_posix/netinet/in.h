/* Copyright The Phorepoc Authors
 * SPDX-License-Identifier: AGPL-3.0-only WITH LicenseRef-Phorepoc-Build-Output-Exception-1.0 */

/* netinet/in.h -- OURS (Phorepoc): Open C's own header uses u_short and u_int32_t without including <sys/types.h>, so a program
 * that includes it first does not compile; POSIX wants it to stand alone. */
#ifndef PH_NETINET_IN_H
#define PH_NETINET_IN_H
#include <sys/types.h>
#include_next <netinet/in.h>
#endif

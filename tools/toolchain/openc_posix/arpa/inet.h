/* Copyright The Phorepoc Authors
 * SPDX-License-Identifier: AGPL-3.0-only WITH LicenseRef-Phorepoc-Build-Output-Exception-1.0 */

/* arpa/inet.h -- OURS (Phorepoc): Open C's own header needs the types of <sys/types.h> and <netinet/in.h> and includes neither. */
#ifndef PH_ARPA_INET_H
#define PH_ARPA_INET_H
#include <sys/types.h>
#include <netinet/in.h>
#include_next <arpa/inet.h>
#endif

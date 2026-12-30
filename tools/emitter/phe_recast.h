/* Copyright The Phorepoc Authors
 * SPDX-License-Identifier: AGPL-3.0-only */

/* reinterpret_cast as a function, for the cast census only (build_mmp_x32.py, LP64_CAST_CENSUS): GCC warns when a C cast makes an
 * address out of a smaller number, and never when reinterpret_cast does. The number makes every place a function of its own, or
 * GCC would report only the first place of each pair of types. */
#if defined(__cplusplus) && !defined(PHE_RECAST_H)
#define PHE_RECAST_H
template <int N> struct phe_recast {
	template <class T, class U> static inline T to(U& u) { return (T)u; }
	template <class T, class U> static inline T to(const U& u) { return (T)u; }
};
#define reinterpret_cast phe_recast<__COUNTER__>::to
#endif

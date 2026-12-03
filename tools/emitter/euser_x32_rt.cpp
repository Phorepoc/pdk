// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only WITH LicenseRef-Phorepoc-Build-Output-Exception-1.0

// euser_x32_rt.cpp -- the two leaves the statically linked x32 C++ ABI runtime needs from euser.
// The typeinfo classes of the distro libsupc++.a (linked by build_euser_x32.py) have deleting
// destructors, which end in the sized operator delete (C++14); and the library is built with
// -fstack-protector-strong, so its members call __stack_chk_fail. A smashed stack in euser is a
// panic, never a silent return: the platform's "this cannot happen" (User::Invariant).
// No writable data (euser is XIP).
#include <e32std.h>

void operator delete(TAny* aPtr, TUint) __NO_THROW
	{
	operator delete(aPtr);
	}

extern "C" void __stack_chk_fail()
	{
	for (;;)
		User::Invariant();
	}

#ifdef __i386__
// i686: the 32-bit libsupc++ (non-PIC) calls the hidden __stack_chk_fail_local, which the C library's
// libssp_nonshared.a normally supplies
extern "C" __attribute__((visibility("hidden"))) void __stack_chk_fail_local()
	{
	__stack_chk_fail();
	}
#endif

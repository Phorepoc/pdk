// Copyright The Phorepoc Authors
// SPDX-License-Identifier: EPL-2.0 OR GPL-2.0-or-later

package phlink

import "testing"

func TestParsePs(t *testing.T) {
	p := parsePs("  PID THR PRI NAME\n   42   3 350 SysAp[100058f3]0001\n    7   1 -10 odd\nkill: junk\n")
	if len(p) != 2 || p[0].PID != 42 || p[0].Threads != 3 || p[0].Name != "SysAp[100058f3]0001" || p[1].Priority != -10 {
		t.Fatalf("parsePs: %+v", p)
	}
}

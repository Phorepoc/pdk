// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

package phlink

import (
	"testing"
)

func TestWordSum(t *testing.T) {
	// 01 00 00 00 | 02 00 00 00 | ff (padded: ff 00 00 00)
	if s := WordSum([]byte{1, 0, 0, 0, 2, 0, 0, 0, 0xff}); s != 0x102 {
		t.Fatalf("got %x", s)
	}
	if s := WordSum([]byte{0xff, 0xff, 0xff, 0xff, 2, 0, 0, 0}); s != 1 { // wraps at 32 bits
		t.Fatalf("got %x", s)
	}
}

func TestClassify(t *testing.T) {
	d := &Driver{}
	cases := []struct {
		line string
		kind string
	}{
		{"[EKERN] _E32Startup reached HwInit0 -- from-source kernel is running!", "boot.start"},
		{"[EKERN][slot] running slot B (one-shot boot), slot B len=0x035dc000", "boot.slot"},
		{"phlink: UPLOAD OK len=035dc000 sum=931b25fc", "upload.verdict"},
		{"[EKERN] *** ExcFault: exception dispatched ***", "fault"},
		{"[EKERN]     category='KERN-EXEC'", "panic"},
		{"[EKERN][mon] free RAM KB=0x000cd1b8", "mon.ram"},
		{"[EKERN][mon] sd io: calls=0x00000109 sectors=0x00000200 ms=0x00000010", "mon.sdio"},
		{"[EKERN][key] power down", "key.power"},
	}
	for _, c := range cases {
		ev := d.Classify(c.line)
		found := false
		for _, e := range ev {
			found = found || e.Kind == c.kind
		}
		if !found {
			t.Errorf("%q: want %s, got %+v", c.line, c.kind, ev)
		}
	}
	// glued monitor lines yield both events
	ev := d.Classify("[EKERN][mon] busy% cpu0..3 = 00 12 00 99[EKERN][mon] free RAM KB=0x00000010")
	if len(ev) != 2 || ev[0].Data["busy"].([]int)[3] != 99 {
		t.Fatalf("glued: %+v", ev)
	}
	if !d.BootStart("[EKERN] _E32Startup reached HwInit0 -- x") || d.BootStart("[EKERN] KernelMain entered") {
		t.Fatal("BootStart")
	}
	// the 64-bit kernel's first line starts a boot too; its later [aboot] lines do not
	if !d.BootStart("[aboot] Phorepoc AArch64 LP64 ekern bootstrap (EL2) -- flexible memory model, VMSAv8-64") ||
		d.BootStart("  [aboot] RAM base = 0x0000000040000000") {
		t.Fatal("BootStart arm64")
	}
	if ev := d.Classify("[ctor] TDfc done"); len(ev) != 0 {
		t.Fatalf("noise classified: %+v", ev)
	}
}

// the golden boot replays the previous slot B run's SD log: its first line and slot line belong to that run
// A trial has an end only on the 64-bit kernel; a boot whose slot line is missing counts as one.
func TestTrialSeconds(t *testing.T) {
	d := &Driver{}
	const boot = "[EKERN] _E32Startup reached HwInit0 -- from-source kernel is running!"
	see := func(line string) { d.BootStart(line); d.Classify(line) }
	want := func(what, slot string, n int) {
		t.Helper()
		if got := d.TrialSeconds(slot); got != n {
			t.Fatalf("%s: %d s, want %d", what, got, n)
		}
	}
	see("[EKERN][slot] running slot B (one-shot boot), slot B len=0x0cf5e000")
	want("32-bit slot B", "B", 0)
	see(boot)
	want("next boot, no slot line yet", "", 600)
	see("[EKERN][slot] running slot B (one-shot boot), slot B len=0dc55000")
	want("64-bit slot B", "B", 600)
	want("slot A", "A", 0)
}

func TestReplayStartsNoBoot(t *testing.T) {
	var d Driver
	if !d.BootStart("[EKERN] _E32Startup reached HwInit0 -- from-source kernel is running!") {
		t.Fatal("the golden boot's own first line must start a boot")
	}
	d.BootStart("[EKERN][slot] ===== replay begins")
	if d.BootStart("[aboot] Phorepoc AArch64 kernel bootstrap") {
		t.Fatal("a replayed first line started a boot")
	}
	if ev := d.Classify("[EKERN][slot] running slot B (one-shot boot)"); len(ev) != 0 {
		t.Fatalf("a replayed slot line gave events %v", ev)
	}
	d.BootStart("[EKERN][slot] ===== replay ends")
	if !d.BootStart("[aboot] Phorepoc AArch64 kernel bootstrap") {
		t.Fatal("a first line after the replay must start a boot")
	}
}

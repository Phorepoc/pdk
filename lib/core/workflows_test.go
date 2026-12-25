// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

package core_test

import (
	"crypto/rand"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/Phorepoc/pdk/lib/core"
	"github.com/Phorepoc/pdk/lib/device"
)

func TestInputScript(t *testing.T) {
	r := newRig(t, 10)
	res, err := r.s.Exec(ctx(t, 10*time.Second), "test", "input", device.Args{
		"script": "key lsk 10\ntap 100 200; swipe up\n# a comment\nwait 20\ntext a1\nshot 0"})
	if err != nil {
		t.Fatal(err)
	}
	steps := res.([]core.InputStep)
	if len(steps) != 6 {
		t.Fatalf("%d steps: %+v", len(steps), steps)
	}
	time.Sleep(100 * time.Millisecond)
	got := strings.Join(r.ph.Input, "|")
	for _, want := range []string{"K a4 0|K a4 1", "T c80064 0", "K 41 0|K 41 1|K 31 0"} {
		if !strings.Contains(got, want) {
			t.Errorf("input %q missing %q", got, want)
		}
	}
	if _, err := r.s.Exec(ctx(t, 5*time.Second), "test", "input", device.Args{"script": "key lsk 10; jump 3"}); err == nil ||
		!strings.Contains(err.Error(), "unknown step") {
		t.Fatalf("bad step accepted: %v", err)
	}
}

func TestPushWaitReportsTheNewBoot(t *testing.T) {
	r := newRig(t, 30)
	img := make([]byte, 200000)
	rand.Read(img)
	p := filepath.Join(t.TempDir(), "symbian.img")
	if err := writeFile(p, img); err != nil {
		t.Fatal(err)
	}
	// read "before" only once boot #1 is recorded, or the wait takes it for the new boot and never sees slot B
	waitFirstBoot(t, r)
	before := r.s.Health().Boot
	res, err := r.m.Exec(ctx(t, 60*time.Second), r.s, "test", "push", device.Args{"file": p, "unverified": true, "wait": "running slot B", "wait_timeout_s": 30})
	if err != nil {
		t.Fatal(err)
	}
	rep := res.(map[string]any)["boot"].(core.BootReport)
	if rep.Boot <= before || !strings.Contains(rep.Matched, "running slot B") {
		t.Fatalf("report %+v (before #%d)", rep, before)
	}

	// the two boots differ: the new one ran slot B
	d, err := r.s.Exec(ctx(t, 5*time.Second), "test", "diff_boots", device.Args{"a": before, "b": rep.Boot})
	if err != nil {
		t.Fatal(err)
	}
	diff := d.(core.BootDiff)
	if !anyContains(diff.OnlyB, "slot B") {
		t.Fatalf("diff %+v", diff)
	}
	br, err := r.s.Exec(ctx(t, 5*time.Second), "test", "boot_report", device.Args{"boot": 0})
	if err != nil || br.(core.BootReport).Boot != rep.Boot {
		t.Fatalf("boot_report %+v %v", br, err)
	}
}

// waitFirstBoot returns once the rig's first boot (slot A) is recorded, which happens asynchronously: a push that starts before
// takes that record for a reset of the phone and stops.
func waitFirstBoot(t *testing.T, r *rig) {
	t.Helper()
	for deadline := time.Now().Add(10 * time.Second); r.s.Health().Boot == 0; time.Sleep(20 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("the rig never booted")
		}
	}
}

func anyContains(ls []string, s string) bool {
	for _, l := range ls {
		if strings.Contains(l, s) {
			return true
		}
	}
	return false
}

// A re-arm the phone answers but that still comes back on slot A is re-armed again (Manager.Exec).
func TestRearmRetriesWhenSlotALanded(t *testing.T) {
	r := newRig(t, 30)
	waitFirstBoot(t, r)
	img := make([]byte, 4096)
	p := filepath.Join(t.TempDir(), "symbian.img")
	if err := os.WriteFile(p, img, 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := r.m.Exec(ctx(t, 60*time.Second), r.s, "test", "push", device.Args{"file": p, "unverified": true,
		"wait": "running slot B", "wait_timeout_s": 30}); err != nil {
		t.Fatal(err)
	}
	r.ph.LoseArms = 1
	res, err := r.m.Exec(ctx(t, 60*time.Second), r.s, "test", "rearm", device.Args{"wait": "running slot B",
		"wait_timeout_s": 30})
	if err != nil {
		t.Fatal(err)
	}
	out := res.(map[string]any)
	inner, ok := out["result"].(map[string]any)
	if !ok || inner["rearm_retries"] != 1 {
		t.Fatalf("result %+v", out)
	}
	if h := r.s.Health(); h.Slot != "B" {
		t.Fatalf("landed on slot %q", h.Slot)
	}
}

func TestPushRearmsWhenSlotALanded(t *testing.T) {
	r := newRig(t, 30)
	waitFirstBoot(t, r)
	p := filepath.Join(t.TempDir(), "symbian.img")
	if err := os.WriteFile(p, make([]byte, 4096), 0o644); err != nil {
		t.Fatal(err)
	}
	r.ph.LoseArms = 1
	res, err := r.m.Exec(ctx(t, 60*time.Second), r.s, "test", "push", device.Args{"file": p, "unverified": true,
		"wait": "running slot B", "wait_timeout_s": 30})
	if err != nil {
		t.Fatal(err)
	}
	// at least one re-arm (how many depends on how the push armed: upload or delta + re-arm), and it ends on slot B
	if inner, ok := res.(map[string]any)["result"].(map[string]any); !ok || inner["rearm_retries"] == nil || inner["rearm_retries"].(int) < 1 {
		t.Fatalf("result %+v", res)
	}
	if h := r.s.Health(); h.Slot != "B" {
		t.Fatalf("landed on slot %q", h.Slot)
	}
}

// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

package core

import (
	"context"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/Phorepoc/pdk/lib/store"
)

// A new boot that never names its slot (a release image that does not send its early log) is given up on after the
// grace time, not after the whole slot wait: every re-arm of such an image came back 150 s late.
func TestWaitSlotGivesUpOnABootThatNamesNoSlot(t *testing.T) {
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer st.Close()
	b, err := st.NewBoot("t", time.Now())
	if err != nil {
		t.Fatal(err)
	}
	s := NewSession("t", nullDriver{}, nullOpener{}, st, NewBus())
	old := slotGrace
	slotGrace = 300 * time.Millisecond
	defer func() { slotGrace = old }()
	t0 := time.Now()
	slot, err := waitSlot(context.Background(), s, b-1, 30*time.Second)
	if err == nil || slot != "" || !strings.Contains(err.Error(), "named no slot") {
		t.Fatalf("slot %q, err %v", slot, err)
	}
	if d := time.Since(t0); d > 5*time.Second {
		t.Fatalf("gave up after %s", d)
	}
	// and a boot that has not come yet is still waited for up to the limit
	t0 = time.Now()
	if _, err := waitSlot(context.Background(), s, b, 700*time.Millisecond); err == nil || !strings.Contains(err.Error(), "no slot line within") {
		t.Fatalf("err %v", err)
	}
	if d := time.Since(t0); d < 600*time.Millisecond {
		t.Fatalf("gave up on a boot that had not come after only %s", d)
	}
}

// A boot whose log is already longer than one query page when the wait first looks at it: the wanted line is near the
// start. (A release image's log arrives as one late burst; "[menuwarm] done" in it was waited for until the timeout,
// 2026-12-23, because the first look took only the newest lines.)
func TestWaitBootScansFromTheBootsFirstLine(t *testing.T) {
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer st.Close()
	b, err := st.NewBoot("t", time.Now())
	if err != nil {
		t.Fatal(err)
	}
	const n = 25000
	now := time.Now().UnixMilli()
	batch := make([]store.Line, 0, n)
	for i := 0; i < n; i++ {
		text := fmt.Sprintf("[EKERN] line %d", i)
		if i == 100 {
			text = "[user] PH: [menuwarm] done (0)"
		}
		batch = append(batch, store.Line{Device: "t", Boot: b, TS: now, Text: text})
	}
	if err := st.AddLines(batch); err != nil {
		t.Fatal(err)
	}
	s := NewSession("t", nullDriver{}, nullOpener{}, st, NewBus())
	if got := s.Health().Boot; got != b {
		t.Fatalf("the session resumed boot %d, want %d", got, b)
	}
	r, err := s.waitBoot(context.Background(), b-1, `menuwarm\] done`, 10*time.Second, "")
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(r.Matched, "[menuwarm] done") {
		t.Fatalf("matched %q", r.Matched)
	}
}

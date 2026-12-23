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

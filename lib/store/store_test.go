// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

package store

import (
	"context"
	"strings"
	"testing"
	"time"
)

// A read still holding its rows must not block the writer: with one shared connection a slow search stalled line
// ingestion (2026-11-05).
func TestWriteDuringOpenRead(t *testing.T) {
	s, err := Open(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	boot, err := s.NewBoot("phone", time.Now())
	if err != nil {
		t.Fatal(err)
	}
	if err := s.AddLines([]Line{{Device: "phone", Boot: boot, TS: 1, Text: "a"}, {Device: "phone", Boot: boot, TS: 2, Text: "b"}}); err != nil {
		t.Fatal(err)
	}
	rows, err := s.rd.Query(`SELECT id FROM lines`)
	if err != nil {
		t.Fatal(err)
	}
	defer rows.Close()
	if !rows.Next() {
		t.Fatal("no rows")
	}
	done := make(chan error, 1)
	go func() { done <- s.AddLines([]Line{{Device: "phone", Boot: boot, TS: 3, Text: "c"}}) }()
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("the write waited for the open read")
	}
	got, err := s.Lines(LineQuery{Device: "phone", Boot: boot, Grep: "c"})
	if err != nil || len(got) != 1 {
		t.Fatalf("Lines after the write: %v %v", got, err)
	}
}

func TestLinesWithin(t *testing.T) {
	s, err := Open(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	var batch []Line
	for i := 0; i < 1000; i++ {
		text := "noise"
		if i%97 == 0 {
			text = "rare marker"
		}
		batch = append(batch, Line{Device: "d", Boot: int64(1 + i/300), Text: text})
	}
	if err := s.AddLines(batch); err != nil {
		t.Fatal(err)
	}
	defer func(w int64) { lineWindow = w }(lineWindow)
	lineWindow = 64 // many windows
	q := LineQuery{Device: "d", Grep: "rare", Limit: 5}
	want, err := s.Lines(q)
	if err != nil {
		t.Fatal(err)
	}
	got, stopped, err := s.LinesWithin(q, time.Minute)
	if err != nil || stopped != 0 {
		t.Fatalf("LinesWithin: err %v stopped %d", err, stopped)
	}
	if len(got) != len(want) || len(got) != 5 {
		t.Fatalf("got %d lines, want %d (5)", len(got), len(want))
	}
	for i := range got {
		if got[i].ID != want[i].ID {
			t.Fatalf("line %d: id %d, want %d", i, got[i].ID, want[i].ID)
		}
	}
	// a zero budget: one window, then the id the search stopped at
	got, stopped, err = s.LinesWithin(LineQuery{Device: "d", Grep: "rare", Limit: 50}, 0)
	if err != nil || stopped == 0 || len(got) == 0 && stopped > 1000 {
		t.Fatalf("zero budget: err %v stopped %d lines %d", err, stopped, len(got))
	}
	for _, l := range got {
		if l.ID < stopped {
			t.Fatalf("line %d below the reported stop %d", l.ID, stopped)
		}
	}
	// continuing below the stop finds the rest
	rest, _, err := s.LinesWithin(LineQuery{Device: "d", Grep: "rare", Limit: 50, Before: stopped}, time.Minute)
	if err != nil || len(rest)+len(got) != 11 {
		t.Fatalf("continue: err %v, %d + %d lines, want 11", err, len(rest), len(got))
	}
}

// an abandoned search must give its connection back: the reads after it wait for one otherwise
func TestLinesCancelled(t *testing.T) {
	s, err := Open(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	text := strings.Repeat("a", 400)
	for i := 0; i < 20; i++ {
		batch := make([]Line, 5000)
		for j := range batch {
			batch[j] = Line{Device: "d", Boot: 1, Text: text}
		}
		if err := s.AddLines(batch); err != nil {
			t.Fatal(err)
		}
	}
	slow := LineQuery{Device: "d", Any: []string{"a%b1", "aab2", "aab3", "aab4", "aab5", "aab6", "aab7", "aab8"}}
	start := time.Now()
	if _, err := s.Lines(slow); err != nil {
		t.Fatal(err)
	}
	full := time.Since(start)
	ctx, cancel := context.WithTimeout(context.Background(), full/20)
	defer cancel()
	slow.Ctx = ctx
	start = time.Now()
	_, err = s.Lines(slow)
	if took := time.Since(start); err == nil || took > full/2 {
		t.Fatalf("cancelled search: err %v after %v, the whole search takes %v", err, took, full)
	}
	if n := s.rd.Stats().InUse; n != 0 {
		t.Fatalf("%d connections still in use", n)
	}
}

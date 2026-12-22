// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

package phlink

import (
	"errors"
	"strings"
	"testing"
)

// A capture whose row frames all arrived has nothing missing; one that lost a frame names the rows of the band.
func TestMissingRows(t *testing.T) {
	got := make([]bool, 640)
	for y := range got {
		got[y] = true
	}
	if e := missingRows(got); e.missing != 0 {
		t.Fatalf("a whole capture reports %d missing rows", e.missing)
	}
	for y := 490; y <= 503; y++ { // the band seen on 2026-12-22: 14 rows of zero pixels
		got[y] = false
	}
	e := missingRows(got)
	if e.missing != 14 || e.first != 490 || e.last != 503 || e.height != 640 {
		t.Fatalf("got %+v, want 14 rows 490..503 of 640", e)
	}
	var err error = e
	var inc errShotIncomplete
	if !errors.As(err, &inc) || !strings.Contains(err.Error(), "14 of 640 rows never arrived (rows 490..503), 0 frame sequence numbers skipped") {
		t.Fatalf("error %q", err)
	}
	if e := missingRows(nil); e.missing != 0 {
		t.Fatalf("no rows at all reports %d missing", e.missing)
	}
}

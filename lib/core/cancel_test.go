// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

package core_test

import (
	"context"
	"strings"
	"testing"
	"time"

	"github.com/Phorepoc/pdk/lib/core"
	"github.com/Phorepoc/pdk/lib/device"
	"github.com/Phorepoc/pdk/lib/device/phlink"
	"github.com/Phorepoc/pdk/lib/mock"
	"github.com/Phorepoc/pdk/lib/store"
)

// hangDriver is the phone driver plus one op that runs until its context ends, as a push does whose phone has gone.
type hangDriver struct{ *phlink.Driver }

func (d hangDriver) Ops() []device.OpSpec {
	return append(d.Driver.Ops(), device.OpSpec{Name: "hang", Description: "runs until cancelled"})
}

func (d hangDriver) Exec(ctx context.Context, l device.Link, op string, a device.Args) (any, error) {
	if op != "hang" {
		return d.Driver.Exec(ctx, l, op, a)
	}
	<-ctx.Done()
	// a write after the cancel must be refused too: the port is still there
	if err := l.Write(ctx, []byte{'?'}); err == nil {
		return "wrote after the cancel", nil
	}
	return nil, ctx.Err()
}

func hangRig(t *testing.T) *core.Session {
	t.Helper()
	lines, err := mock.LoadTranscript(fixture, 10)
	if err != nil {
		t.Fatal(err)
	}
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	m := core.NewManager(st)
	s := core.NewSession("pp", hangDriver{&phlink.Driver{}}, mock.New(lines).Opener(), st, m.Bus)
	m.Add(s)
	c, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { m.Run(c); close(done) }()
	t.Cleanup(func() { cancel(); <-done; st.Close() })
	wc, wcc := context.WithTimeout(c, 5*time.Second)
	defer wcc()
	if err := s.WaitConnected(wc); err != nil {
		t.Fatal("never connected:", err)
	}
	return s
}

// The cancel op ends the op in progress, which then sends nothing more; with nothing in progress it is an error.
// (A push whose phone had reset kept sending for 11 minutes, 2026-12-22: a dropped request does not cancel an op.)
func TestCancelEndsTheRunningOp(t *testing.T) {
	s := hangRig(t)
	if _, err := s.Exec(ctx(t, 5*time.Second), "test", "cancel", device.Args{}); err == nil {
		t.Fatal("cancel with no op in progress: want an error")
	}
	type out struct {
		res any
		err error
	}
	ch := make(chan out, 1)
	go func() {
		res, err := s.Exec(context.Background(), "test", "hang", device.Args{})
		ch <- out{res, err}
	}()
	deadline := time.Now().Add(5 * time.Second)
	for s.Health().BusyOp != "hang" {
		if time.Now().After(deadline) {
			t.Fatal("the op never started")
		}
		time.Sleep(5 * time.Millisecond)
	}
	res, err := s.Exec(ctx(t, 5*time.Second), "test", "cancel", device.Args{})
	if err != nil {
		t.Fatal("cancel:", err)
	}
	if m, _ := res.(map[string]string); m["cancelled"] != "hang" {
		t.Fatalf("cancel returned %v; want cancelled = hang", res)
	}
	select {
	case o := <-ch:
		if o.err == nil || !strings.Contains(o.err.Error(), "canceled") {
			t.Fatalf("the op ended with (%v, %v); want a cancellation error", o.res, o.err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("the op did not end after the cancel")
	}
	if b := s.Health().BusyOp; b != "" {
		t.Fatalf("busy_op %q after the cancel; want none", b)
	}
}

// The health report carries the trial time left exactly when the boot is a trial boot (slot B).
func TestHealthHasTheTrialTimeLeft(t *testing.T) {
	r := newRig(t, 0)
	deadline := time.Now().Add(5 * time.Second)
	for r.s.Health().BootStarted.IsZero() {
		if time.Now().After(deadline) {
			t.Skip("the transcript recorded no boot")
		}
		time.Sleep(10 * time.Millisecond)
	}
	h := r.s.Health()
	if (h.Slot == "B") != (h.TrialLeft != nil) {
		t.Fatalf("slot %q, trial_left_s %v: want it for slot B only", h.Slot, h.TrialLeft)
	}
	if h.TrialLeft != nil && (*h.TrialLeft > 600 || *h.TrialLeft < 0) {
		t.Fatalf("trial_left_s %v right after the boot; want 0..600", *h.TrialLeft)
	}
}

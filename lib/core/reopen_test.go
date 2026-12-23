// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

package core

import (
	"context"
	"io"
	"sync"
	"testing"
	"time"

	"github.com/Phorepoc/pdk/lib/store"
	"github.com/Phorepoc/pdk/lib/transport"
)

// gonePort is a port whose device has left: every read fails.
type gonePort struct{}

func (gonePort) Read([]byte) (int, error)    { return 0, io.ErrUnexpectedEOF }
func (gonePort) Write(b []byte) (int, error) { return len(b), nil }
func (gonePort) Close() error                { return nil }
func (gonePort) Name() string                { return "gone" }
func (gonePort) Alive() bool                 { return true }

// rebootOpener opens once, then finds no device until back; it notes when the device was opened again.
type rebootOpener struct {
	mu       sync.Mutex
	opened   int
	back     time.Time
	reopened chan time.Time
	away     time.Duration
}

func (o *rebootOpener) Describe() string { return "reboot" }
func (o *rebootOpener) Open(context.Context) (transport.Port, error) {
	o.mu.Lock()
	defer o.mu.Unlock()
	if o.opened == 0 {
		o.opened++
		o.back = time.Now().Add(o.away)
		return gonePort{}, nil
	}
	if time.Now().Before(o.back) {
		return nil, transport.ErrNotFound
	}
	if o.opened == 1 {
		o.opened++
		o.reopened <- time.Now()
	}
	return nil, transport.ErrNotFound
}

// A phone that reboots is opened within a moment of its return. The doubling interval looked for it at 3.75 s and then
// at 7.75 s after it left: one that came back at 4 s was left unread for almost 4 s, and lost its early log.
func TestReopenSoonAfterTheDeviceReturns(t *testing.T) {
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	o := &rebootOpener{away: 4 * time.Second, reopened: make(chan time.Time, 1)}
	s := NewSession("t", nullDriver{}, o, st, NewBus())
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { s.Run(ctx); close(done) }()
	defer func() { cancel(); <-done; time.Sleep(100 * time.Millisecond); st.Close() }()
	select {
	case at := <-o.reopened:
		if late := at.Sub(o.back); late > 700*time.Millisecond {
			t.Fatalf("opened %s after the device came back", late)
		}
	case <-time.After(15 * time.Second):
		t.Fatal("never opened again")
	}
}

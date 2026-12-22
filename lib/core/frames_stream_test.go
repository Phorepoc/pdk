// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

package core

import (
	"context"
	"encoding/binary"
	"math/rand"
	"testing"
	"time"

	"github.com/Phorepoc/pdk/lib/device"
	"github.com/Phorepoc/pdk/lib/store"
	"github.com/Phorepoc/pdk/lib/transport"
)

// a driver and an opener that do nothing: the splitter needs neither
type nullDriver struct{}

func (nullDriver) Name() string                   { return "null" }
func (nullDriver) Ops() []device.OpSpec           { return nil }
func (nullDriver) BootStart(string) bool          { return false }
func (nullDriver) Classify(string) []device.Event { return nil }
func (nullDriver) Exec(context.Context, device.Link, string, device.Args) (any, error) {
	return nil, nil
}

type nullOpener struct{}

func (nullOpener) Describe() string                             { return "null" }
func (nullOpener) Open(context.Context) (transport.Port, error) { return nil, transport.ErrNotFound }

// frameBytes is one frame as the phone sends it (device.Frame's wire format): header + payload + byte sum.
func frameBytes(typ byte, seq uint16, payload []byte) []byte {
	b := make([]byte, frameHdr+len(payload))
	copy(b, frameMagic)
	b[4] = typ
	binary.LittleEndian.PutUint16(b[6:], seq)
	binary.LittleEndian.PutUint32(b[8:], uint32(len(payload)))
	var sum uint32
	for _, c := range payload {
		sum += uint32(c)
	}
	binary.LittleEndian.PutUint32(b[12:], sum)
	copy(b[frameHdr:], payload)
	return b
}

// The splitter must hand over every frame of a stream of log text and frames, however the reads cut it. (A screenshot
// lost one frame in a hundred captures, 2026-12-22, with the phone recording the frame as sent: this rules the
// splitter in or out.) Payloads are random bytes, so they contain magic bytes and line ends at random.
func TestIngestDeliversEveryFrame(t *testing.T) {
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer st.Close()
	s := NewSession("t", nullDriver{}, nullOpener{}, st, NewBus())
	go func() { // the store writer is not running here: take the log lines so feed never waits
		for range s.lines {
		}
	}()
	frames, stop := s.subscribeFrames()
	defer stop()
	rng := rand.New(rand.NewSource(1))
	const n = 20000
	var stream []byte
	for i := 0; i < n; i++ {
		if rng.Intn(2) == 0 { // a piece of log between two frames, cut anywhere (as the phone's 1024-byte log transfers are)
			l := make([]byte, rng.Intn(1024))
			for k := range l {
				l[k] = "[user] PH: alf: x=0123456789abcdef\n"[rng.Intn(35)]
			}
			stream = append(stream, l...)
		}
		p := make([]byte, 3000+rng.Intn(1080))
		rng.Read(p)
		stream = append(stream, frameBytes(2, uint16(i), p)...)
	}
	got := 0
	next := uint16(0)
	drain := func() {
		for {
			select {
			case f := <-frames:
				if !f.SumOK {
					t.Fatalf("frame %d: checksum mismatch", f.Seq)
				}
				if f.Seq != next {
					t.Fatalf("frame %d arrived where %d was expected (%d delivered)", f.Seq, next, got)
				}
				next++
				got++
			default:
				return
			}
		}
	}
	now := time.Now()
	for off := 0; off < len(stream); {
		var k int
		switch rng.Intn(4) {
		case 0:
			k = 1 + rng.Intn(8) // tiny reads: a header or a magic split across reads
		case 1:
			k = 512
		default:
			k = 1 + rng.Intn(16384)
		}
		if off+k > len(stream) {
			k = len(stream) - off
		}
		now = now.Add(time.Millisecond)
		s.ingest(stream[off:off+k], now)
		off += k
		drain()
	}
	drain()
	if got != n {
		t.Fatalf("%d of %d frames delivered (frame errors %d)", got, n, s.fr.errors.Load())
	}
}

// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

package phlink

import (
	"context"
	"encoding/binary"
	"io"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Phorepoc/pdk/lib/device"
)

// pushPhone takes an image push (full or delta) and, once resetAfter payload bytes have arrived, starts a new boot
// (a boot line, no answer), as the slot B trial watchdog did to the push of boot 5384. It answers the delta hash
// request with an all-zero slot.
type pushPhone struct {
	mu         sync.Mutex
	lines      []string
	frames     chan device.Frame
	blocks     int // hash answer: this many zero hashes
	resetAfter int
	got        int // payload bytes before the reset
	after      int // bytes written after the reset
	reset      bool
}

func (p *pushPhone) Write(ctx context.Context, b []byte) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.reset {
		p.after += len(b)
		return nil
	}
	if len(b) == 9 && b[0] == 'Y' { // the slot's block hashes
		hs := make([]byte, 4*p.blocks)
		end := make([]byte, 8)
		binary.LittleEndian.PutUint32(end, blobHashes)
		binary.LittleEndian.PutUint32(end[4:], uint32(len(hs)))
		p.frames <- device.Frame{Type: frameBlobData, Payload: hs, SumOK: true}
		p.frames <- device.Frame{Type: frameBlobEnd, Payload: end, SumOK: true}
		return nil
	}
	if len(b) == 9 { // a command header ('U', 'G', 'X')
		return nil
	}
	p.got += len(b)
	if p.got >= p.resetAfter {
		p.reset = true
		p.lines = append(p.lines, "[aboot] Phorepoc AArch64 slot A bootstrap")
	}
	return nil
}

func (p *pushPhone) Mark() device.Mark {
	p.mu.Lock()
	defer p.mu.Unlock()
	return device.Mark(len(p.lines))
}
func (p *pushPhone) LinesSince(m device.Mark, max int) []string {
	p.mu.Lock()
	defer p.mu.Unlock()
	if int(m) >= len(p.lines) {
		return nil
	}
	return append([]string(nil), p.lines[m:]...)
}
func (p *pushPhone) WaitLine(ctx context.Context, m device.Mark, re *regexp.Regexp) ([]string, error) {
	<-ctx.Done()
	return nil, io.EOF
}
func (p *pushPhone) Blob(string) (io.ReadCloser, int64, error)           { return nil, 0, io.EOF }
func (p *pushPhone) Progress(string, int64, int64)                       {}
func (p *pushPhone) Emit(device.Event)                                   {}
func (p *pushPhone) Frames() (<-chan device.Frame, func())               { return p.frames, func() {} }
func (p *pushPhone) PutBlob(string, string, any, []byte) (string, error) { return "", nil }

func pushImage(n int) []byte {
	b := make([]byte, n)
	for i := range b {
		b[i] = byte(i*7 + 1)
	}
	return b
}

// A reset in the middle of a push ends it: nothing reaches the new boot. Before, the rest of the image went into
// golden's early boot on every reconnect and the phone reset every 13 s (boots 5385-5437).
func TestPushStopsAtAReset(t *testing.T) {
	for _, mode := range []string{"full", "delta"} {
		img := pushImage(8 * deltaBlock)
		p := &pushPhone{frames: make(chan device.Frame, 8), blocks: len(img) / deltaBlock, resetAfter: 3 * 16384}
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		_, err := (&Driver{}).upload(ctx, p, device.Args{"mode": mode, "reboot": true}, img)
		cancel()
		if err == nil || !strings.Contains(err.Error(), "reset") {
			t.Fatalf("%s: err = %v; want the reset error", mode, err)
		}
		if p.got != 3*16384 {
			t.Fatalf("%s: %d payload bytes before the reset; want %d", mode, p.got, 3*16384)
		}
		if p.after != 0 {
			t.Fatalf("%s: %d bytes sent after the reset; want 0", mode, p.after)
		}
	}
}

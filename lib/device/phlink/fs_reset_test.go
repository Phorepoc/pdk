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

// fsPhone answers every complete fs write request with status 0, and after resetAfter answered chunks starts a new
// boot (a boot line, no answer), as the slot B trial watchdog did mid-upload on boot 5258.
type fsPhone struct {
	mu         sync.Mutex
	lines      []string
	frames     chan device.Frame
	resetAfter int
	answered   int
	writes     int // request headers seen after the reset
	reset      bool
	left       uint32
}

func (f *fsPhone) Write(ctx context.Context, b []byte) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.left > 0 { // a payload
		f.left -= uint32(len(b))
		if f.left > 0 {
			return nil
		}
		if f.answered == f.resetAfter {
			f.reset = true
			f.lines = append(f.lines, "[aboot] Phorepoc AArch64 slot A bootstrap")
			return nil
		}
		f.answered++
		st := make([]byte, 8)
		end := make([]byte, 8)
		binary.LittleEndian.PutUint32(end, blobFS)
		binary.LittleEndian.PutUint32(end[4:], 8)
		f.frames <- device.Frame{Type: frameBlobData, Payload: st, SumOK: true}
		f.frames <- device.Frame{Type: frameBlobEnd, Payload: end, SumOK: true}
		return nil
	}
	if f.reset {
		f.writes++
	}
	f.left = binary.LittleEndian.Uint32(b[1:])
	return nil
}

func (f *fsPhone) Mark() device.Mark {
	f.mu.Lock()
	defer f.mu.Unlock()
	return device.Mark(len(f.lines))
}
func (f *fsPhone) LinesSince(m device.Mark, max int) []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	if int(m) >= len(f.lines) {
		return nil
	}
	return append([]string(nil), f.lines[m:]...)
}
func (f *fsPhone) WaitLine(context.Context, device.Mark, *regexp.Regexp) ([]string, error) {
	return nil, io.EOF
}
func (f *fsPhone) Blob(string) (io.ReadCloser, int64, error)           { return nil, 0, io.EOF }
func (f *fsPhone) Progress(string, int64, int64)                       {}
func (f *fsPhone) Emit(device.Event)                                   {}
func (f *fsPhone) Frames() (<-chan device.Frame, func())               { return f.frames, func() {} }
func (f *fsPhone) PutBlob(string, string, any, []byte) (string, error) { return "", nil }

// A reset in the middle of an upload ends it: no request reaches the new boot (boot 5259 got 40 s of retries).
func TestFsWriteAllStopsAtAReset(t *testing.T) {
	f := &fsPhone{frames: make(chan device.Frame, 64), resetAfter: 2}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	n, err := (&Driver{}).fsWriteAll(ctx, f, `c:\data\x.sis`, make([]byte, 10*fsMaxChunk), 0)
	if err == nil || !strings.Contains(err.Error(), "reset") {
		t.Fatalf("err = %v; want the reset error", err)
	}
	if n != 2*fsMaxChunk {
		t.Fatalf("written %d; want %d", n, 2*fsMaxChunk)
	}
	if f.writes != 0 {
		t.Fatalf("%d requests sent after the reset; want 0", f.writes)
	}
}

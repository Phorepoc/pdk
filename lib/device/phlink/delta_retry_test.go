package phlink

import (
	"context"
	"encoding/binary"
	"fmt"
	"io"
	"regexp"
	"sync"
	"testing"
	"time"

	"github.com/Phorepoc/pdk/lib/device"
)

// fakePhone answers the delta protocol ('Y' block hashes, 'X' runs, 'Z' commit) over a slot held in memory. failAt
// lists run offsets whose next write fails once ("phlink: PATCH FAILED"), as one SD write failed on boot 4400.
type fakePhone struct {
	mu     sync.Mutex
	cond   *sync.Cond
	slot   []byte
	lines  []string
	frames chan device.Frame
	failAt map[uint32]int
	garble func(string) string // changes an answer line on its way
	xOff   uint32
	xLeft  uint32
	xBuf   []byte
	xCount int
}

func newFakePhone(slot []byte, failAt map[uint32]int) *fakePhone {
	f := &fakePhone{slot: slot, frames: make(chan device.Frame, 1024), failAt: failAt}
	f.cond = sync.NewCond(&f.mu)
	return f
}

func (f *fakePhone) line(s string) {
	if f.garble != nil {
		s = f.garble(s)
	}
	f.lines = append(f.lines, s)
	f.cond.Broadcast()
}

func (f *fakePhone) Write(ctx context.Context, b []byte) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.xLeft > 0 {
		f.xBuf = append(f.xBuf, b...)
		f.xLeft -= uint32(len(b))
		if f.xLeft == 0 {
			if f.failAt[f.xOff] > 0 {
				f.failAt[f.xOff]--
				f.line(fmt.Sprintf("phlink: PATCH FAILED off=%08x len=%08x", f.xOff, len(f.xBuf)))
			} else {
				copy(f.slot[f.xOff:], f.xBuf)
				f.line(fmt.Sprintf("phlink: PATCH OK off=%08x len=%08x", f.xOff, len(f.xBuf)))
			}
		}
		return nil
	}
	a, n := binary.LittleEndian.Uint32(b[1:]), binary.LittleEndian.Uint32(b[5:])
	switch b[0] {
	case 'Y':
		hs := BlockHashes(pad512(f.slot[:a]))
		data := make([]byte, 4*len(hs))
		for i, h := range hs {
			binary.LittleEndian.PutUint32(data[4*i:], h)
		}
		end := make([]byte, 8)
		binary.LittleEndian.PutUint32(end, blobHashes)
		binary.LittleEndian.PutUint32(end[4:], uint32(len(data)))
		f.frames <- device.Frame{Type: frameBlobData, Payload: data, SumOK: true}
		f.frames <- device.Frame{Type: frameBlobEnd, Payload: end, SumOK: true}
	case 'X':
		f.xOff, f.xLeft, f.xBuf = a, n, nil
		f.xCount++
	case 'Z':
		h := CombinedHash(BlockHashes(pad512(f.slot[:a])))
		v := "OK"
		if h != n {
			v = "FAILED"
		}
		f.line(fmt.Sprintf("phlink: COMMIT %s len=%08x hash=%08x", v, a, h))
	}
	return nil
}

func (f *fakePhone) Mark() device.Mark {
	f.mu.Lock()
	defer f.mu.Unlock()
	return device.Mark(len(f.lines))
}

func (f *fakePhone) WaitLine(ctx context.Context, m device.Mark, re *regexp.Regexp) ([]string, error) {
	stop := context.AfterFunc(ctx, func() { f.mu.Lock(); f.cond.Broadcast(); f.mu.Unlock() })
	defer stop()
	f.mu.Lock()
	defer f.mu.Unlock()
	for i := int(m); ; {
		for ; i < len(f.lines); i++ {
			if r := re.FindStringSubmatch(f.lines[i]); r != nil {
				return r, nil
			}
		}
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		f.cond.Wait()
	}
}

func (f *fakePhone) LinesSince(device.Mark, int) []string                { return nil }
func (f *fakePhone) Blob(string) (io.ReadCloser, int64, error)           { return nil, 0, io.EOF }
func (f *fakePhone) Progress(string, int64, int64)                       {}
func (f *fakePhone) Emit(device.Event)                                   {}
func (f *fakePhone) Frames() (<-chan device.Frame, func())               { return f.frames, func() {} }
func (f *fakePhone) PutBlob(string, string, any, []byte) (string, error) { return "", nil }

func deltaImages() (old, img []byte) {
	img = make([]byte, 4*deltaBlock)
	for i := range img {
		img[i] = byte(i * 7)
	}
	old = append([]byte(nil), img...)
	old[deltaBlock+5]++   // run 1
	old[3*deltaBlock+9]++ // run 3
	return
}

// A run the phone fails to write once is sent again and the push completes.
func TestPushDeltaRetriesAFailedRun(t *testing.T) {
	old, img := deltaImages()
	f := newFakePhone(old, map[uint32]int{3 * deltaBlock: 1})
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	r, err := (&Driver{}).pushDelta(ctx, f, img, false)
	if err != nil {
		t.Fatalf("pushDelta: %v", err)
	}
	res := r.(DeltaResult)
	if res.Retries != 1 || f.xCount != 3 {
		t.Fatalf("retries %d, X commands %d; want 1 and 3", res.Retries, f.xCount)
	}
	if string(f.slot) != string(img) {
		t.Fatal("slot B does not hold the image")
	}
}

// A run that keeps failing ends the push after three tries.
func TestPushDeltaGivesUpAfterThreeTries(t *testing.T) {
	old, img := deltaImages()
	f := newFakePhone(old, map[uint32]int{deltaBlock: 5})
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if _, err := (&Driver{}).pushDelta(ctx, f, img, false); err == nil {
		t.Fatal("pushDelta succeeded with a run that never writes")
	}
	if f.xCount != 3 {
		t.Fatalf("X commands %d; want 3", f.xCount)
	}
}

// Another CPU's character inside the prefix does not hide the answer (boot 6037: "pshlink: PATCH OK").
func TestPushDeltaReadsAnAnswerWithAGarbledPrefix(t *testing.T) {
	old, img := deltaImages()
	f := newFakePhone(old, nil)
	f.garble = func(s string) string { return "ps" + s[1:] }
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	r, err := (&Driver{}).pushDelta(ctx, f, img, false)
	if err != nil {
		t.Fatalf("pushDelta: %v", err)
	}
	if res := r.(DeltaResult); res.Retries != 0 {
		t.Fatalf("retries %d; want 0", res.Retries)
	}
}

// A run whose answer is lost is sent again; the push completes.
func TestPushDeltaRepeatsARunWithoutAnAnswer(t *testing.T) {
	defer func(d time.Duration) { patchWait = d }(patchWait)
	patchWait = 50 * time.Millisecond
	old, img := deltaImages()
	f := newFakePhone(old, nil)
	lost := false
	f.garble = func(s string) string {
		if !lost {
			lost = true
			return "phlink: PA[user]TCH OK"
		}
		return s
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	r, err := (&Driver{}).pushDelta(ctx, f, img, false)
	if err != nil {
		t.Fatalf("pushDelta: %v", err)
	}
	if res := r.(DeltaResult); res.Retries != 1 || string(f.slot) != string(img) {
		t.Fatalf("retries %d; want 1 and the image in the slot", res.Retries)
	}
}

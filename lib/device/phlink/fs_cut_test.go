// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

package phlink

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/Phorepoc/pdk/lib/device"
)

// cutPhone is an fsPhone whose link refuses writes under an ended context, as the session's does, and which ends the
// op's context right after the header of request number cutAt.
type cutPhone struct {
	fsPhone
	cancel  context.CancelFunc
	cutAt   int
	headers int
	offs    []uint32 // the offset of every write request
}

func (c *cutPhone) Write(ctx context.Context, b []byte) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	header := c.left == 0
	if !header {
		c.offs = append(c.offs, uint32(b[0])|uint32(b[1])<<8|uint32(b[2])<<16|uint32(b[3])<<24)
	}
	err := c.fsPhone.Write(ctx, b)
	if header {
		if c.headers++; c.headers == c.cutAt {
			c.cancel()
		}
	}
	return err
}

func newCut(cutAt int) (*cutPhone, context.Context) {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	return &cutPhone{fsPhone: fsPhone{frames: make(chan device.Frame, 256), resetAfter: 1 << 30}, cancel: cancel, cutAt: cutAt}, ctx
}

// An op that ends between a request's header and its payload still sends the payload: without it the phone waits for the
// announced bytes, takes the next commands for them and is silent (2026-12-27).
func TestFsWriteAllFinishesTheRequestItBegan(t *testing.T) {
	c, ctx := newCut(3)
	defer c.cancel()
	n, err := (&Driver{}).fsWriteAll(ctx, c, `e:\disk.qcow2`, make([]byte, 10*fsMaxChunk), 0)
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("err = %v; want the cancel", err)
	}
	if c.left != 0 {
		t.Fatalf("the phone still waits for %d bytes", c.left)
	}
	if c.headers != 3 || n != 3*fsMaxChunk {
		t.Fatalf("%d requests, %d bytes; want 3 and %d", c.headers, n, 3*fsMaxChunk)
	}
}

// The rest of an upload that was cut short starts where it is told and replaces nothing before it.
func TestFsWriteAllFromAnOffset(t *testing.T) {
	c, ctx := newCut(0)
	defer c.cancel()
	n, err := (&Driver{}).fsWriteAll(ctx, c, `e:\disk.qcow2`, make([]byte, 5*fsMaxChunk), 3*fsMaxChunk)
	if err != nil || n != 5*fsMaxChunk {
		t.Fatalf("n = %d, err = %v", n, err)
	}
	if len(c.offs) != 2 || c.offs[0] != 3*fsMaxChunk || c.offs[1] != 4*fsMaxChunk {
		t.Fatalf("offsets %v", c.offs)
	}
}

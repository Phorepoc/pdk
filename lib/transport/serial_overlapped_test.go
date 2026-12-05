// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

//go:build windows

package transport

import (
	"bytes"
	"fmt"
	"sync"
	"testing"

	"golang.org/x/sys/windows"
)

// growStack recurses with a large frame so the goroutine's stack is copied (moved) while I/O may be pending.
//
//go:noinline
func growStack(n int) byte {
	var pad [512]byte
	pad[n%512] = byte(n)
	if n == 0 {
		return pad[0]
	}
	return growStack(n-1) + pad[n%512]
}

func pipePair(t *testing.T, name string) (server, client windows.Handle) {
	t.Helper()
	p, _ := windows.UTF16PtrFromString(name)
	server, err := windows.CreateNamedPipe(p, windows.PIPE_ACCESS_DUPLEX|windows.FILE_FLAG_OVERLAPPED,
		windows.PIPE_TYPE_BYTE|windows.PIPE_READMODE_BYTE|windows.PIPE_WAIT, 1, 1<<16, 1<<16, 0, nil)
	if err != nil {
		t.Fatalf("CreateNamedPipe: %v", err)
	}
	client, err = windows.CreateFile(p, windows.GENERIC_READ|windows.GENERIC_WRITE, 0, nil, windows.OPEN_EXISTING,
		windows.FILE_FLAG_OVERLAPPED, 0)
	if err != nil {
		t.Fatalf("CreateFile: %v", err)
	}
	return server, client
}

// TestOverlappedIOStress: the fs_write upload shape (thousands of sequential 3 KB writes, each answered) through overlappedIO,
// with stacks forced to move between the calls; every byte must come back intact and the process must not fault.
func TestOverlappedIOStress(t *testing.T) {
	const workers, rounds, size = 4, 1500, 3 << 10
	var wg sync.WaitGroup
	errs := make(chan error, workers)
	for w := 0; w < workers; w++ {
		server, client := pipePair(t, fmt.Sprintf(`\\.\pipe\phe-ovl-test-%d-%d`, windows.GetCurrentProcessId(), w))
		defer windows.CloseHandle(server)
		defer windows.CloseHandle(client)
		wg.Add(2)
		go func() { // echo side
			defer wg.Done()
			buf := make([]byte, size)
			for i := 0; i < rounds; i++ {
				got := 0
				for got < size {
					n, err := overlappedIO(server, buf[got:], false)
					if err != nil {
						errs <- fmt.Errorf("server read %d: %v", i, err)
						return
					}
					got += n
				}
				growStack(i % 64)
				if _, err := overlappedIO(server, buf, true); err != nil {
					errs <- fmt.Errorf("server write %d: %v", i, err)
					return
				}
			}
		}()
		go func(w int) { // the uploader
			defer wg.Done()
			out, in := make([]byte, size), make([]byte, size)
			for i := 0; i < rounds; i++ {
				for k := range out {
					out[k] = byte(i + k + w)
				}
				growStack((i * 7) % 64)
				if _, err := overlappedIO(client, out, true); err != nil {
					errs <- fmt.Errorf("client write %d: %v", i, err)
					return
				}
				got := 0
				for got < size {
					n, err := overlappedIO(client, in[got:], false)
					if err != nil {
						errs <- fmt.Errorf("client read %d: %v", i, err)
						return
					}
					got += n
					growStack(n % 64)
				}
				if !bytes.Equal(in, out) {
					errs <- fmt.Errorf("round %d: echo differs", i)
					return
				}
			}
		}(w)
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		t.Error(err)
	}
}

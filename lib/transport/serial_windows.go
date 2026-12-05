// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

//go:build windows

package transport

import (
	"reflect"
	"runtime"

	"go.bug.st/serial"
	"golang.org/x/sys/windows"
)

// cancelIO aborts every overlapped read/write pending on the port. go.bug.st/serial's Close is only CloseHandle: with a write
// still pending in the USB serial driver (the phone stopped draining bulk-OUT) the file object stays open until the write
// completes, so the next CreateFile on COMn fails with "Serial port busy". CancelIoEx (documented for exactly this) completes the
// pending operations with ERROR_OPERATION_ABORTED; PurgeComm TXABORT/RXABORT is the portable second try.
func cancelIO(sp serial.Port) {
	_ = sp.ResetOutputBuffer()
	_ = sp.ResetInputBuffer()
	if h := portHandle(sp); h != 0 {
		_ = windows.CancelIoEx(h, nil)
	}
}

// portHandle is the library's Windows handle (its windowsPort.handle field), 0 if it cannot be found.
func portHandle(sp serial.Port) windows.Handle {
	v := reflect.ValueOf(sp)
	if v.Kind() == reflect.Pointer && !v.IsNil() {
		if f := v.Elem().FieldByName("handle"); f.IsValid() && f.CanUint() {
			return windows.Handle(f.Uint())
		}
	}
	return 0
}

// portRead / portWrite replace go.bug.st/serial's Read and Write. The library passes the address of a uint32 on the goroutine's
// stack as ReadFile/WriteFile's byte count together with an OVERLAPPED. For an operation that goes pending, Windows may write
// that count when the I/O completes; a Go stack moves when it grows, so a completion after a move writes 4 bytes into memory the
// goroutine no longer owns. PhoneLab died that way (2026-12-03, ~1200 sequential fs_write uploads: an access violation in
// net/http's deferreturn on a pointer whose low 32 bits had been zeroed). The ReadFile/WriteFile documentation: the count should
// be NULL for overlapped I/O and GetOverlappedResult reports it. These pass NULL, keep the OVERLAPPED alive until the wait
// returns, and otherwise behave as the library: a read that times out (the port's read timeout) returns (0, nil).
func portRead(sp serial.Port, b []byte) (int, error) {
	if h := portHandle(sp); h != 0 {
		return overlappedIO(h, b, false)
	}
	return sp.Read(b)
}

func portWrite(sp serial.Port, b []byte) (int, error) {
	if h := portHandle(sp); h != 0 {
		return overlappedIO(h, b, true)
	}
	return sp.Write(b)
}

func overlappedIO(h windows.Handle, b []byte, write bool) (int, error) {
	ev, err := windows.CreateEvent(nil, 1, 0, nil)
	if err != nil {
		return 0, err
	}
	defer windows.CloseHandle(ev)
	ov := &windows.Overlapped{HEvent: ev}
	if write {
		err = windows.WriteFile(h, b, nil, ov)
	} else {
		err = windows.ReadFile(h, b, nil, ov)
	}
	if err != nil && err != windows.ERROR_IO_PENDING {
		return 0, err
	}
	// queued or already done: always wait for the result, so the kernel never completes into memory that was given back
	var n uint32
	err = windows.GetOverlappedResult(h, ov, &n, true)
	runtime.KeepAlive(ov)
	runtime.KeepAlive(b)
	return int(n), err
}

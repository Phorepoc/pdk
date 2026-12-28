// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

package phlink

// File access on the phone (the IDE view's Project panel): phlink's 'F' command. The PC sends {len LE32, op LE32}
// then len payload bytes; the kernel link hands it to the user-side helper phfs.exe through the file-service LDD
// (the device side of phlink defines the payloads) and the answer comes back as blob kind 4:
// {status LE32 (a Symbian error code, 0 = ok), data}.

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/binary"
	"fmt"
	"io"
	"os"
	"path"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/Phorepoc/pdk/lib/device"
)

const (
	blobFS = 4

	fsOpList   = 1
	fsOpRead   = 2
	fsOpWrite  = 3
	fsOpDelete = 4

	// the terminal requests: phfs.exe bridges them to the phetty daemon's ttys
	ttyOpList   = 5
	ttyOpNew    = 6
	ttyOpRead   = 7
	ttyOpWrite  = 8
	ttyOpResize = 9
	ttyOpKill   = 10

	// type_chars: phfs.exe sends each character to the focused window group as a key event with its code and no scan
	// code (EModifierPureKeycode by default): the FEP passes punctuation such as ! that the text op's scan codes lose
	keyOpText = 14

	fsBigChunk = 60 << 10 // the same with the cap "fsbig" (a 145 MB file: a minute instead of twenty)
	fsMaxChunk = 3072     // a write chunk / read length the link takes in one request
	// fsHeaderGap: between a file request's header and its payload, for a log transfer in flight to finish (a 1 KB
	// bulk IN takes well under a millisecond at high speed; 20 ms leaves room for a busy DFC thread)
	fsHeaderGap = 20 * time.Millisecond
)

func fsOps() []device.OpSpec {
	return []device.OpSpec{
		{Name: "fs_list", Capability: "files",
			Description: "List a directory on the phone (needs caps 'fs': phfs.exe in the image). path = \"/\" lists the drives, " +
				"else \"/C:/dir\". pattern = a glob on the names (case-insensitive, as on the phone). " +
				"Returns {entries:[{name,type:\"d\"|\"f\",size,mtime}]}.",
			Params: []device.Param{
				{Name: "path", Type: "string", Required: true, Description: "/ or /C:/dir"},
				{Name: "pattern", Type: "string", Description: "glob on the entry names, e.g. Freecell*; default all"},
			}},
		{Name: "fs_read", Capability: "files",
			Description: "Read len (default and max 3072) bytes of a file from offset. Returns {data_b64, eof}.",
			Params: []device.Param{
				{Name: "path", Type: "string", Required: true},
				{Name: "offset", Type: "int", Description: "default 0"},
				{Name: "len", Type: "int", Description: "default/max 3072"},
			}},
		{Name: "fs_write", Capability: "files",
			Description: "Write a whole file (text, file or blob: any size, sent in chunks) or one chunk (data_b64, max 3072 " +
				"bytes, at offset; truncate = replace the file first). Creates the folder. Returns {written}.",
			Params: []device.Param{
				{Name: "path", Type: "string", Required: true},
				{Name: "text", Type: "string", Description: "whole file: literal contents"},
				{Name: "file", Type: "string", Description: "whole file: a server-side source file"},
				{Name: "blob", Type: "string", Description: "whole file: sha256 of an uploaded blob"},
				{Name: "data_b64", Type: "string", Description: "one chunk, max 3072 bytes"},
				{Name: "offset", Type: "int", Description: "the chunk's offset, default 0; with a whole file: send only what comes after it (the rest of an upload that was cut short)"},
				{Name: "truncate", Type: "bool", Description: "replace the file (the first chunk of an upload)"},
			}},
		{Name: "fs_delete", Capability: "files",
			Description: "Delete a file, or a folder with everything in it. A whole drive is refused.",
			Params:      []device.Param{{Name: "path", Type: "string", Required: true, Description: "/C:/dir/file"}}},
		{Name: "tty_list", Capability: "tty",
			Description: "The phetty daemon's ttys: {ttys:[{id,cols,rows,shell,end,title}]}. Fails with \"not found\" when phettyd " +
				"is not running; start = start it.",
			Params: []device.Param{{Name: "start", Type: "bool", Description: "start phettyd if it is not running"}}},
		{Name: "tty_new", Capability: "tty", Description: "Open a new tty (a shell). Returns {id}.",
			Params: []device.Param{{Name: "cols", Type: "int"}, {Name: "rows", Type: "int"},
				{Name: "shell", Type: "string", Description: "eshell (default) or zsh; a phone without that shell runs the other"}}},
		{Name: "tty_read", Capability: "tty",
			Description: "Terminal output of a tty from sequence number from (0 = the whole scrollback). Returns {seq, next, text}.",
			Params:      []device.Param{{Name: "id", Type: "int", Required: true}, {Name: "from", Type: "int"}}},
		{Name: "tty_write", Capability: "tty",
			Description: "Type into a tty: raw terminal input (\r = Enter; ANSI arrows).",
			Params:      []device.Param{{Name: "id", Type: "int", Required: true}, {Name: "text", Type: "string", Required: true}}},
		{Name: "tty_resize", Capability: "tty", Description: "Resize a tty (restarts its shell).",
			Params: []device.Param{{Name: "id", Type: "int", Required: true}, {Name: "cols", Type: "int", Required: true},
				{Name: "rows", Type: "int", Required: true}}},
		{Name: "tty_kill", Capability: "tty", Description: "Close a tty and its shell.",
			Params: []device.Param{{Name: "id", Type: "int", Required: true}}},
		{Name: "type_chars", Capability: "files",
			Description: "Type text as characters through the window server (key events with the character code, no scan " +
				"code; needs phekeys.exe, the UI image). With the default modifiers (PureKeycode + Ctrl) the FEP passes every character as " +
				"written -- digits, '#', '!' included -- while the phone reports no keyboard. A line feed = Enter. Returns {typed}.",
			Params: []device.Param{{Name: "text", Type: "string", Required: true, Description: "text to type (max 400 bytes)"},
				{Name: "modifiers", Type: "uint32", Description: "the key events' modifiers (default 0x100080 = EModifierPureKeycode | EModifierCtrl: the FEP passes digits, '#' and punctuation as typed; PureKeycode alone multitaps digits; bit 31 = keypad characters as a repeat)"}}},
	}
}

// symbianErr names the codes a file request can fail with.
func symbianErr(code int32) string {
	names := map[int32]string{ // e32err.h
		-1: "not found", -2: "general error", -3: "cancelled", -4: "out of memory", -5: "not supported", -6: "bad argument",
		-9: "overflow", -11: "already exists", -12: "path not found", -13: "died", -14: "in use",
		-15: "server terminated", -16: "server busy", -18: "phfs.exe is not running on the phone (is it in the image?)",
		-20: "corrupt", -21: "access denied", -22: "locked", -25: "end of file", -26: "disk full", -28: "bad name",
		-33: "timed out", -39: "aborted", -40: "too big", -43: "directory full", -46: "permission denied",
	}
	if n, ok := names[code]; ok {
		return fmt.Sprintf("%s (%d)", n, code)
	}
	return strconv.Itoa(int(code))
}

// finishTime: how long the rest of a request may take once its header is out.
const finishTime = 30 * time.Second

// finishing is the context for the rest of a request whose header is out: neither the op's time limit nor a cancel ends
// it. The phone counts the announced bytes and holds its log until they are there; a request cut between its header and
// its payload left it waiting (2026-12-27: a 145 MB upload met the op's limit there, and the link was silent for three
// hours, every later command being taken for the missing payload).
func finishing(ctx context.Context) (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.WithoutCancel(ctx), finishTime)
}

// fsRequest sends one 'F' request and waits for the kind-4 blob; returns the data after the status. A request that has
// begun is always finished, its reply included (a late reply would be taken for the next request's).
func (d *Driver) fsRequest(ctx context.Context, l device.Link, op uint32, payload []byte) ([]byte, error) {
	frames, stop := l.Frames()
	defer stop()
	// the header alone first, as a push does: the phone switches to receiving the request (phlink EUpFs) and holds its
	// log; a payload arriving in the same write met a log transfer still in flight, and concurrent IN/OUT at high speed
	// wedges the link with a core spinning (2026-10-20, phe package install: 3 KB writes, every few requests)
	if err := l.Write(ctx, cmd9('F', uint32(len(payload)), op)); err != nil {
		return nil, err
	}
	ctx, cancel := finishing(ctx)
	defer cancel()
	if len(payload) > 0 {
		time.Sleep(fsHeaderGap)
		if err := l.Write(ctx, payload); err != nil {
			return nil, err
		}
	}
	var buf bytes.Buffer
	idle := time.NewTimer(8 * time.Second)
	defer idle.Stop()
	for {
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-idle.C:
			return nil, fmt.Errorf("no answer to the file request (an image without the 'fs' cap, or the link is busy)")
		case f := <-frames:
			if !f.SumOK {
				return nil, fmt.Errorf("file reply frame %d: checksum mismatch", f.Seq)
			}
			switch f.Type {
			case frameBlobData:
				buf.Write(f.Payload)
			case frameBlobEnd:
				if len(f.Payload) < 8 || binary.LittleEndian.Uint32(f.Payload) != blobFS {
					buf.Reset() // another blob (a profile in flight): not ours
					continue
				}
				n := int(binary.LittleEndian.Uint32(f.Payload[4:]))
				if buf.Len() == 0 && n > 0 {
					// an end frame with none of its data: a repeat of the previous reply's end (the phone re-sends a
					// frame whose transfer reported an error; seen as "got 0 of 8" on 20+ MB uploads, 2026-11-12)
					continue
				}
				if n != buf.Len() || n < 4 {
					return nil, fmt.Errorf("file reply: got %d of %d bytes", buf.Len(), n)
				}
				b := buf.Bytes()
				if st := int32(binary.LittleEndian.Uint32(b)); st != 0 {
					return nil, fmt.Errorf("phone: %s", symbianErr(st))
				}
				return b[4:], nil
			}
		}
	}
}

func le32(v uint32) []byte { return binary.LittleEndian.AppendUint32(nil, v) }

func (d *Driver) execFS(ctx context.Context, l device.Link, op string, a device.Args) (any, bool, error) {
	switch op {
	case "fs_list":
		p, err := a.String("path")
		if err != nil {
			return nil, true, err
		}
		pattern := ""
		if a.Has("pattern") {
			if pattern, err = a.String("pattern"); err != nil {
				return nil, true, err
			}
			pattern = strings.ToLower(pattern)
			if _, err := path.Match(pattern, ""); err != nil {
				return nil, true, fmt.Errorf("pattern %q: %w", pattern, err)
			}
		}
		// a folder longer than one reply comes in pages: a page that stops early ends with "+ <next index>", and the
		// next request is the path + NUL + that index (a helper without paging sends one page, as before)
		entries := []map[string]any{}
		req := []byte(p)
		for page := 0; page < 1000; page++ {
			data, err := d.fsRequest(ctx, l, fsOpList, req)
			if err != nil {
				return nil, true, err
			}
			next := -1
			for _, line := range strings.Split(string(data), "\n") {
				if n, ok := strings.CutPrefix(line, "+ "); ok {
					next, _ = strconv.Atoi(n)
					continue
				}
				f := strings.SplitN(line, " ", 4)
				if len(f) != 4 {
					continue
				}
				size, _ := strconv.ParseInt(f[1], 10, 64)
				mt, _ := strconv.ParseInt(f[2], 10, 64)
				if pattern != "" {
					if ok, _ := path.Match(pattern, strings.ToLower(f[3])); !ok {
						continue
					}
				}
				entries = append(entries, map[string]any{"name": f[3], "type": f[0], "size": size, "mtime": mt})
			}
			if next <= 0 {
				break
			}
			req = append(append([]byte(p), 0), strconv.Itoa(next)...)
		}
		return map[string]any{"entries": entries}, true, nil
	case "fs_read":
		p, err := a.String("path")
		if err != nil {
			return nil, true, err
		}
		off, err := a.UintOr("offset", 32, 0)
		if err != nil {
			return nil, true, err
		}
		n, err := a.UintOr("len", 32, fsMaxChunk)
		if err != nil {
			return nil, true, err
		}
		if n > fsMaxChunk {
			n = fsMaxChunk
		}
		payload := append(append(le32(uint32(off)), le32(uint32(n))...), p...)
		data, err := d.fsRequest(ctx, l, fsOpRead, payload)
		if err != nil {
			return nil, true, err
		}
		return map[string]any{"data_b64": base64.StdEncoding.EncodeToString(data), "eof": uint64(len(data)) < n}, true, nil
	case "fs_write":
		p, err := a.String("path")
		if err != nil {
			return nil, true, err
		}
		off, err := a.UintOr("offset", 32, 0)
		if err != nil {
			return nil, true, err
		}
		if !a.Has("data_b64") {
			// a whole file (text, a server-side file or a stored blob), as the other drivers take it: written in
			// link-sized chunks, the first one replacing the file
			data, err := wholeFile(l, a)
			if err != nil {
				return nil, true, err
			}
			if off > uint64(len(data)) {
				return nil, true, fmt.Errorf("offset %d is behind the end of the data (%d bytes)", off, len(data))
			}
			n, err := d.fsWriteAll(ctx, l, p, data, int(off))
			if err != nil {
				return nil, true, fmt.Errorf("after %d of %d bytes: %w", n, len(data), err)
			}
			return map[string]any{"written": n}, true, nil
		}
		b64, err := a.String("data_b64")
		if err != nil {
			return nil, true, err
		}
		data, err := base64.StdEncoding.DecodeString(b64)
		if err != nil {
			return nil, true, fmt.Errorf("data_b64: %v", err)
		}
		if len(data) > fsMaxChunk {
			return nil, true, fmt.Errorf("at most %d bytes per write", fsMaxChunk)
		}
		flags := uint32(0)
		if t, _ := a["truncate"].(bool); t {
			flags = 1
		}
		payload := append(append(append(le32(uint32(off)), le32(flags)...), le32(uint32(len(p)))...), p...)
		payload = append(payload, data...)
		res, err := d.fsRequest(ctx, l, fsOpWrite, payload)
		if err != nil {
			return nil, true, err
		}
		w := len(data)
		if len(res) >= 4 {
			w = int(binary.LittleEndian.Uint32(res))
		}
		return map[string]any{"written": w}, true, nil
	case "fs_delete":
		p, err := a.String("path")
		if err != nil {
			return nil, true, err
		}
		if _, err := d.fsRequest(ctx, l, fsOpDelete, []byte(p)); err != nil {
			return nil, true, err
		}
		return map[string]any{"deleted": p}, true, nil
	case "ps", "kill", "settime":
		return d.execProc(ctx, l, op, a)
	case "tty_list", "tty_new", "tty_read", "tty_write", "tty_resize", "tty_kill":
		return d.execTty(ctx, l, op, a)
	case "type_chars":
		t, err := a.String("text")
		if err != nil {
			return nil, true, err
		}
		if len(t) > 400 {
			return nil, true, fmt.Errorf("type_chars: %d bytes, at most 400 per call", len(t))
		}
		mods, _ := a.UintOr("modifiers", 32, 0x100080)
		data, err := d.fsRequest(ctx, l, keyOpText, append(le32(uint32(mods)), []byte(t)...))
		if err != nil {
			return nil, true, err
		}
		if len(data) < 4 {
			return nil, true, fmt.Errorf("type_chars: short reply (%d bytes): phfs.exe without type support?", len(data))
		}
		return map[string]any{"typed": binary.LittleEndian.Uint32(data)}, true, nil
	}
	return nil, false, nil
}

// TtyInfo is one line of tty_list.
type TtyInfo struct {
	ID    int    `json:"id"`
	Cols  int    `json:"cols"`
	Rows  int    `json:"rows"`
	Shell int    `json:"shell"` // 0 dead, 1 running, 2 running and restarted
	End   uint32 `json:"end"`   // sequence number of the next byte
	Title string `json:"title"`
}

func (d *Driver) execTty(ctx context.Context, l device.Link, op string, a device.Args) (any, bool, error) {
	num := func(k string, def uint64) uint32 { v, _ := a.UintOr(k, 32, def); return uint32(v) }
	var payload []byte
	code := map[string]uint32{"tty_list": ttyOpList, "tty_new": ttyOpNew, "tty_read": ttyOpRead, "tty_write": ttyOpWrite,
		"tty_resize": ttyOpResize, "tty_kill": ttyOpKill}[op]
	switch op {
	case "tty_list":
		f := uint32(0)
		if v, _ := a["start"].(bool); v {
			f = 1
		}
		payload = le32(f)
	case "tty_new":
		payload = append(le32(num("cols", 0)), le32(num("rows", 0))...)
		if sh, _ := a["shell"].(string); sh != "" {
			kind := uint32(0) // TPheShellKind: 0 ESHELL, 1 zsh
			switch strings.ToLower(sh) {
			case "eshell":
			case "zsh":
				kind = 1
			default:
				return nil, true, fmt.Errorf("tty_new: shell %q: eshell or zsh", sh)
			}
			payload = append(payload, le32(kind)...)
		}
	case "tty_read":
		payload = append(le32(num("id", 0)), le32(num("from", 0))...)
	case "tty_write":
		t, err := a.String("text")
		if err != nil {
			return nil, true, err
		}
		if len(t) > fsMaxChunk {
			return nil, true, fmt.Errorf("at most %d bytes per write", fsMaxChunk)
		}
		payload = append(le32(num("id", 0)), t...)
	case "tty_resize":
		payload = append(append(le32(num("id", 0)), le32(num("cols", 80))...), le32(num("rows", 24))...)
	case "tty_kill":
		payload = le32(num("id", 0))
	}
	data, err := d.fsRequest(ctx, l, code, payload)
	if err != nil {
		if strings.HasPrefix(err.Error(), "phone: not supported") {
			return nil, true, fmt.Errorf("the phone's image predates the terminal service (phfs.exe without tty support): push a newer image")
		}
		if strings.HasPrefix(err.Error(), "phone: not found") && op == "tty_list" {
			return nil, true, fmt.Errorf("phetty is not running on the phone (start it, or the image was built with PHETTY=exclude)")
		}
		return nil, true, err
	}
	switch op {
	case "tty_list":
		ttys := []TtyInfo{}
		for _, line := range strings.Split(string(data), "\n") {
			f := strings.SplitN(line, " ", 6)
			if len(f) < 5 {
				continue
			}
			var t TtyInfo
			t.ID, _ = strconv.Atoi(f[0])
			t.Cols, _ = strconv.Atoi(f[1])
			t.Rows, _ = strconv.Atoi(f[2])
			t.Shell, _ = strconv.Atoi(f[3])
			e, _ := strconv.ParseUint(f[4], 10, 32)
			t.End = uint32(e)
			if len(f) == 6 {
				t.Title = f[5]
			}
			ttys = append(ttys, t)
		}
		return map[string]any{"ttys": ttys}, true, nil
	case "tty_new":
		if len(data) < 4 {
			return nil, true, fmt.Errorf("tty_new: short reply")
		}
		return map[string]any{"id": int(binary.LittleEndian.Uint32(data))}, true, nil
	case "tty_read":
		if len(data) < 4 {
			return nil, true, fmt.Errorf("tty_read: short reply")
		}
		seq := binary.LittleEndian.Uint32(data)
		b := data[4:]
		return map[string]any{"seq": seq, "next": seq + uint32(len(b)), "text": string(b), "bytes": b}, true, nil
	}
	return map[string]any{"ok": true}, true, nil
}

// wholeFile: the bytes of an fs_write given as text, a server-side file or a stored blob.
func wholeFile(l device.Link, a device.Args) ([]byte, error) {
	switch {
	case a.Has("text"):
		s, err := a.String("text")
		return []byte(s), err
	case a.Has("file"):
		name, err := a.String("file")
		if err != nil {
			return nil, err
		}
		return os.ReadFile(name)
	case a.Has("blob"):
		sha, err := a.String("blob")
		if err != nil {
			return nil, err
		}
		rc, _, err := l.Blob(sha)
		if err != nil {
			return nil, err
		}
		defer rc.Close()
		return io.ReadAll(rc)
	}
	return nil, fmt.Errorf("fs_write needs data_b64 (one chunk at offset), text, file or blob")
}

// fsWriteAll writes data as the whole file, or its rest from start on (an upload that was cut short): chunk 0 truncates, each chunk carries its offset, so a chunk the link
// dropped (no answer while the link is busy) is simply sent again.
func (d *Driver) fsWriteAll(ctx context.Context, l device.Link, p string, data []byte, start int) (int, error) {
	off := start
	// a reset mid-transfer (the slot B trial watchdog ends a long upload) must end the transfer: retrying sent the
	// rest of a 50 MB SIS into the next boot -- golden's early boot -- and wedged its USB serial for 11 hours
	// (2026-12-21, boot 5259). Every chunk and every retry first checks the lines since the start for a new boot.
	m := l.Mark()
	reset := func() error {
		lines := l.LinesSince(m, 100000)
		for _, ln := range lines {
			if d.BootStart(ln) {
				return fmt.Errorf("the phone reset during the transfer (a new boot started): stopped, nothing more sent")
			}
		}
		m += device.Mark(len(lines))
		return nil
	}
	chunk := fsMaxChunk
	if len(data)-off > 16*fsMaxChunk {
		if v, err := d.version(ctx, l); err == nil && slices.Contains(v.Caps, "fsbig") {
			chunk = fsBigChunk
		}
	}
	for first := true; first || off < len(data); first = false {
		end := off + chunk
		if end > len(data) {
			end = len(data)
		}
		flags := uint32(0)
		if off == 0 {
			flags = 1
		}
		payload := append(append(append(le32(uint32(off)), le32(flags)...), le32(uint32(len(p)))...), p...)
		payload = append(payload, data[off:end]...)
		var err error
		for try := 0; try < 5; try++ {
			if err = reset(); err != nil {
				return off, err
			}
			if err = ctx.Err(); err != nil { // the op's limit or a cancel: between two requests, never inside one
				break
			}
			if _, err = d.fsRequest(ctx, l, fsOpWrite, payload); err == nil || ctx.Err() != nil {
				break
			}
		}
		if err != nil {
			return off, err
		}
		off = end
		l.Progress("send", int64(off), int64(len(data)))
	}
	return off, nil
}

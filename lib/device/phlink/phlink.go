// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

// Package phlink drives the phone running Phorepoc over phlink: the kernel-side CDC ACM function of
// the device side of phlink (A/B slots). Wire protocol, host -> phone:
//
//	'R'                       reboot (watchdog)
//	'B'                       re-arm slot B (one-shot) + reboot
//	'U' len:LE32 sum:LE32 ... upload len bytes into slot B; sum = word sum, zero-padded
//	'P' addr:LE32 count:LE32  log count (<=64) words: "phlink: P <addr8> = <val8>"
//	'W' addr:LE32 value:LE32  write a word: "phlink: W <addr8> = <readback8>"
//
// Phone -> host is the kernel log as text lines; replies are lines in it.
package phlink

import (
	"context"
	"encoding/binary"
	"fmt"
	"io"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"github.com/Phorepoc/pdk/lib/device"
)

func init() {
	mk := func(cfg map[string]any) (device.Driver, error) { return &Driver{}, nil }
	device.Register("phlink", mk)
	device.Register("pinephone", mk) // deprecated alias of "phlink", so an existing config keeps working. layering: ok
}

// SlotBMax mirrors the device's slot-B size limit.
const SlotBMax = 1024 << 20

type Driver struct {
	live liveState
	scr  screenState
	// inside the golden boot's replay of the previous slot B run's SD log: those lines are the earlier boot's, so its
	// first line and its slot line must not start a boot or set this one's slot
	replay   atomic.Bool
	endless  atomic.Bool  // the running image ends no trial on its own (see TrialSeconds)
	replayAt atomic.Int64 // when it began (unix ms): a replay is a burst of seconds; one with no end line after
	// replayMax is over (the board reset mid-replay), so the next boot's first line counts again
}

const replayMax = 60 * time.Second

// screenState is what the phone's log says about the display, for the touch op: a tap on a blanked screen wakes it
// (the lights controller consumes the pointer down, so the app sees a stray up), and in landscape the OS pixel space
// is the portrait panel rotated (wserv: x,y -> y,359-x).
type screenState struct {
	off       atomic.Bool
	landscape atomic.Bool
	locked    atomic.Bool // SysAp's keylock (KeylockStateChangedL): the short power key toggles it
}

var (
	reScreenOff  = regexp.MustCompile(`\[EKERN\]\[power\] screen OFF done|\[EKERN\]\[disp\] HAL display state OFF`)
	reScreenOn   = regexp.MustCompile(`\[EKERN\]\[disp\] HAL display state ON`)
	reLayoutRect = regexp.MustCompile(`layout switch\): application rect (\d+)x(\d+)`)
	reKeylock    = regexp.MustCompile(`KeylockStateChangedL\(\): aEnabled=([01])`)
)

func (d *Driver) noteScreen(line string) {
	switch {
	case reBoot.MatchString(line):
		d.scr.off.Store(false)
		d.scr.landscape.Store(false)
		d.scr.locked.Store(false)
	case reScreenOff.MatchString(line):
		d.scr.off.Store(true)
	case reScreenOn.MatchString(line):
		d.scr.off.Store(false)
	}
	if m := reKeylock.FindStringSubmatch(line); m != nil {
		d.scr.locked.Store(m[1] == "1")
	}
	if m := reLayoutRect.FindStringSubmatch(line); m != nil {
		w, _ := strconv.Atoi(m[1])
		h, _ := strconv.Atoi(m[2])
		d.scr.landscape.Store(w > h)
	}
}

func (*Driver) Name() string { return "phlink" }

func (*Driver) Ops() []device.OpSpec {
	return append(append(append(append(baseOps(), remoteOps()...), fsOps()...), recOps()...), procOps()...)
}

func baseOps() []device.OpSpec {
	return []device.OpSpec{
		{Name: "reboot", Capability: "power", Reboots: true,
			Description: "Reboot the phone (watchdog reset). Boots slot B if it is armed, else the golden slot A."},
		{Name: "rearm", Capability: "slots", Reboots: true,
			Description: "Re-arm slot B for one more one-shot trial boot of the image already in it, and reboot."},
		// 150 s: a full 231 MB image is 52 s on the wire plus the phone's hashing and its verdict; less than that left of
		// the trial and the reset cuts the push (2026-12-22: started with 17 s left)
		{Name: "push", Capability: "slots", Reboots: true, NeedsTrialS: 150,
			Description: "Upload an image into slot B, wait for the phone's checksum verdict, then (by default) reboot into it.",
			Params: []device.Param{
				{Name: "blob", Type: "blob", Description: "sha256 of an uploaded image blob"},
				{Name: "file", Type: "file", Description: "path of an image on the server's disk (e.g. .phone-build/symbian.img)"},
				{Name: "reboot", Type: "bool", Description: "reboot into slot B after a good upload (default true)"},
				{Name: "mode", Type: "string", Description: "auto (default: delta if the running image supports it, else full) | full | delta -- delta sends only the 64 KB blocks that differ from slot B"},
				{Name: "unverified", Type: "bool", Description: "push an image that carries no build record at all (kernel bring-up builds made outside the pipeline). Not needed for local changes: an image on a current base is accepted and its build record lists the changes"},
			}},
		{Name: "peek", Capability: "memory",
			Description: "Read 32-bit words from a physical address (registers or RAM).",
			Params: []device.Param{
				{Name: "addr", Type: "uint32", Required: true, Description: "physical address (hex ok: 0x01ca0000)"},
				{Name: "count", Type: "int", Description: "words to read, 1..64 (default 1)"},
			}},
		{Name: "poke", Capability: "memory",
			Description: "Write one 32-bit word to a physical address; returns the readback.",
			Params: []device.Param{
				{Name: "addr", Type: "uint32", Required: true, Description: "physical address"},
				{Name: "value", Type: "uint32", Required: true, Description: "value to write"},
			}},
		{Name: "dump", Capability: "memory",
			Description: "Read several register ranges (\"0x01ca0000:64,0x01c20000:16\"; count in words, any size).",
			Params: []device.Param{
				{Name: "ranges", Type: "string", Required: true, Description: "comma-separated addr:count"},
			}},
	}
}

var (
	// the first line of a boot: the 32-bit bootstrap's, or the 64-bit kernel bootstrap's banner
	reBoot     = regexp.MustCompile(`_E32Startup reached HwInit0|\[aboot\] Phorepoc AArch64 .* bootstrap`)
	reSlot     = regexp.MustCompile(`\[EKERN\]\[slot\] running slot ([AB])\b(.*)`)
	reUpload   = regexp.MustCompile(`phlink: UPLOAD (OK|FAILED) len=([0-9a-fA-F]+) sum=([0-9a-fA-F]+)`)
	reUpProg   = regexp.MustCompile(`phlink: upload ([0-9a-fA-F]{8})$`)
	reExc      = regexp.MustCompile(`\*\*\* ExcFault|\[EKERN\]\[exc\] iR15 faulting PC=(0x[0-9a-fA-F]+)`)
	reCat      = regexp.MustCompile(`\[EKERN\]\s+category='([^']+)'`) // a panic has a category; '' = a normal exit
	reCpu      = regexp.MustCompile(`\[EKERN\]\[mon\] busy% cpu0\.\.3 = (\d+) (\d+) (\d+) (\d+)`)
	reRAM      = regexp.MustCompile(`\[EKERN\]\[mon\] free RAM KB=0x([0-9a-fA-F]+)`)
	reSdIO     = regexp.MustCompile(`\[EKERN\]\[mon\] sd io: calls=0x([0-9a-fA-F]+)(?: sectors=0x([0-9a-fA-F]+))?(?: ms=0x([0-9a-fA-F]+))?`)
	reKey      = regexp.MustCompile(`\[EKERN\]\[key\] power (down|up)`)
	reRebootQ  = regexp.MustCompile(`phlink: reboot requested`)
	reUserMode = regexp.MustCompile(`\[EKERN\]\[slot\].*(healthy|GOOD)`)

	rePeek = regexp.MustCompile(`phlink: P ([0-9a-fA-F]{8}) = ([0-9a-fA-F]{8})`)
	rePoke = regexp.MustCompile(`phlink: W ([0-9a-fA-F]{8}) = ([0-9a-fA-F]{8})`)
)

var (
	reReplayBegin = regexp.MustCompile(`\[EKERN\]\[slot\] ===== replay begins`)
	reReplayEnd   = regexp.MustCompile(`\[EKERN\]\[slot\] ===== replay ends`)
)

// BootStart runs first for every line (then Classify): it also follows the replay window, so a replayed first line
// starts no boot.
func (d *Driver) BootStart(line string) bool {
	if d.replay.Load() && time.Since(time.UnixMilli(d.replayAt.Load())) > replayMax {
		d.replay.Store(false) // (no end line: the board reset mid-replay)
	}
	switch {
	case reReplayBegin.MatchString(line):
		d.replayAt.Store(time.Now().UnixMilli())
		d.replay.Store(true)
	case reReplayEnd.MatchString(line):
		d.replay.Store(false)
	case d.replay.Load():
		return false
	case reBoot.MatchString(line):
		d.endless.Store(false)
		return true
	}
	return false
}

func hexU(s string) uint64 { v, _ := strconv.ParseUint(s, 16, 64); return v }

func (d *Driver) Classify(line string) []device.Event {
	d.noteScreen(line)
	var ev []device.Event
	add := func(kind string, data map[string]any) { ev = append(ev, device.Event{Kind: kind, Data: data}) }
	switch {
	case d.replay.Load() && (reBoot.MatchString(line) || reSlot.MatchString(line)):
		// (the replayed slot B run's own lines: not this boot's start or slot)
	case reBoot.MatchString(line):
		add("boot.start", nil)
	case reSlot.MatchString(line):
		m := reSlot.FindStringSubmatch(line)
		d.endless.Store(strings.Contains(m[2], "len=0x"))
		add("boot.slot", map[string]any{"slot": m[1], "detail": strings.TrimSpace(m[2])})
	case reUpload.MatchString(line):
		m := reUpload.FindStringSubmatch(line)
		add("upload.verdict", map[string]any{"ok": m[1] == "OK", "len": hexU(m[2]), "sum": m[3]})
	case reRebootQ.MatchString(line):
		add("reboot.requested", nil)
	case reKey.MatchString(line):
		add("key.power", map[string]any{"state": reKey.FindStringSubmatch(line)[1]})
	case reUserMode.MatchString(line):
		add("boot.healthy", map[string]any{"text": line})
	}
	// the monitor glues lines together sometimes, so these are not exclusive
	if m := reExc.FindStringSubmatch(line); m != nil {
		d := map[string]any{"text": line}
		if m[1] != "" {
			d["pc"] = m[1]
		}
		add("fault", d)
	}
	if m := reCat.FindStringSubmatch(line); m != nil {
		add("panic", map[string]any{"category": m[1]})
	}
	if m := reCpu.FindStringSubmatch(line); m != nil {
		var c []int
		for _, s := range m[1:] {
			n, _ := strconv.Atoi(s)
			c = append(c, n)
		}
		add("mon.cpu", map[string]any{"busy": c})
	}
	if m := reRAM.FindStringSubmatch(line); m != nil {
		add("mon.ram", map[string]any{"free_kb": hexU(m[1])})
	}
	if m := reSdIO.FindStringSubmatch(line); m != nil {
		add("mon.sdio", map[string]any{"calls": hexU(m[1]), "sectors": hexU(m[2]), "ms": hexU(m[3])})
	}
	return ev
}

func cmd9(c byte, a, b uint32) []byte {
	h := make([]byte, 9)
	h[0] = c
	binary.LittleEndian.PutUint32(h[1:], a)
	binary.LittleEndian.PutUint32(h[5:], b)
	return h
}

// WordSum is the phone's upload checksum (the device's slot-upload end): the sum of the little-endian words, zero-padded.
func WordSum(b []byte) uint32 {
	var s uint32
	n := len(b) &^ 3
	for i := 0; i < n; i += 4 {
		s += binary.LittleEndian.Uint32(b[i:])
	}
	if n < len(b) {
		var t [4]byte
		copy(t[:], b[n:])
		s += binary.LittleEndian.Uint32(t[:])
	}
	return s
}

type Word struct {
	Addr  string `json:"addr"`
	Value string `json:"value"`
}

func (d *Driver) Exec(ctx context.Context, l device.Link, op string, a device.Args) (any, error) {
	if res, ok, err := d.execRemote(ctx, l, op, a); ok {
		return res, err
	}
	switch op {
	case "reboot":
		return nil, l.Write(ctx, []byte{'R'})
	case "rearm":
		m := l.Mark()
		if err := l.Write(ctx, []byte{'B'}); err != nil {
			return nil, err
		}
		// the phone only answers when it cannot re-arm (no valid slot B); otherwise it resets at once
		c, cancel := context.WithTimeout(ctx, 2*time.Second)
		defer cancel()
		if r, err := l.WaitLine(c, m, regexp.MustCompile(`phlink: slot B re-armed r=([0-9a-fA-F]+)`)); err == nil && hexU(r[1]) != 0 {
			return nil, fmt.Errorf("phone refused to re-arm slot B (r=%s): no valid image in slot B", r[1])
		}
		return nil, nil
	case "peek":
		addr, err := a.Uint32("addr")
		if err != nil {
			return nil, err
		}
		n, err := a.UintOr("count", 16, 1)
		if err != nil {
			return nil, err
		}
		return d.peek(ctx, l, addr, int(n))
	case "poke":
		addr, err := a.Uint32("addr")
		if err != nil {
			return nil, err
		}
		val, err := a.Uint32("value")
		if err != nil {
			return nil, err
		}
		m := l.Mark()
		if err := l.Write(ctx, cmd9('W', addr, val)); err != nil {
			return nil, err
		}
		c, cancel := context.WithTimeout(ctx, 5*time.Second)
		defer cancel()
		r, err := l.WaitLine(c, m, rePoke)
		if err != nil {
			return nil, fmt.Errorf("no poke reply: %w", err)
		}
		return Word{Addr: "0x" + r[1], Value: "0x" + r[2]}, nil
	case "dump":
		s, err := a.String("ranges")
		if err != nil {
			return nil, err
		}
		var out []Word
		for _, part := range strings.Split(s, ",") {
			part = strings.TrimSpace(part)
			if part == "" {
				continue
			}
			as, cs, _ := strings.Cut(part, ":")
			addr, err := strconv.ParseUint(as, 0, 32)
			if err != nil {
				return nil, fmt.Errorf("bad range %q", part)
			}
			cnt := uint64(1)
			if cs != "" {
				if cnt, err = strconv.ParseUint(cs, 0, 16); err != nil || cnt == 0 {
					return nil, fmt.Errorf("bad count in %q", part)
				}
			}
			for off := uint64(0); off < cnt; off += 64 {
				w, err := d.peek(ctx, l, uint32(addr+off*4), int(min(64, cnt-off)))
				if err != nil {
					return out, err
				}
				out = append(out, w...)
			}
		}
		return out, nil
	case "push":
		return d.push(ctx, l, a)
	}
	return nil, fmt.Errorf("phlink: unknown op %q", op)
}

func (d *Driver) peek(ctx context.Context, l device.Link, addr uint32, n int) ([]Word, error) {
	if n < 1 || n > 64 {
		return nil, fmt.Errorf("count must be 1..64")
	}
	addr &^= 3
	// The words share the line with the phone's log, and a line can get lost or cut there: ask again until every word came
	got := map[uint64]string{}
	var err error
	for try := 0; try < peekTries && len(got) < n; try++ {
		if err = d.peekOnce(ctx, l, addr, n, got); err != nil && ctx.Err() != nil {
			return nil, err
		}
	}
	if len(got) < n {
		if err == nil {
			err = fmt.Errorf("%d of %d words came", len(got), n)
		}
		return nil, fmt.Errorf("peek reply incomplete: %w", err)
	}
	out := make([]Word, 0, n)
	for i := 0; i < n; i++ {
		a := uint64(addr) + uint64(i)*4
		out = append(out, Word{Addr: fmt.Sprintf("0x%08x", a), Value: got[a]})
	}
	return out, nil
}

const peekTries = 4

func (d *Driver) peekOnce(ctx context.Context, l device.Link, addr uint32, n int, got map[uint64]string) error {
	m := l.Mark()
	if err := l.Write(ctx, cmd9('P', addr, uint32(n))); err != nil {
		return err
	}
	c, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	last := fmt.Sprintf("%08x", addr+uint32(n-1)*4)
	re := regexp.MustCompile(`phlink: P (?i:` + last + `) = `)
	_, err := l.WaitLine(c, m, re)
	for _, s := range l.LinesSince(m, 4096) {
		for _, w := range rePeek.FindAllStringSubmatch(s, -1) {
			v := hexU(strings.ToLower(w[1]))
			if v >= uint64(addr) && v < uint64(addr)+uint64(n)*4 {
				if _, ok := got[v]; !ok {
					got[v] = "0x" + strings.ToLower(w[2])
				}
			}
		}
	}
	return err
}

type PushResult struct {
	Bytes      int         `json:"bytes"`
	Sum        string      `json:"sum"`
	PhoneSum   string      `json:"phone_sum"`
	Seconds    float64     `json:"seconds"`
	KBps       float64     `json:"kbps"`
	Rebooted   bool        `json:"rebooted"`
	Provenance *Provenance `json:"provenance,omitempty"` // the image's build record (nil = an unverified push)
}

func (d *Driver) push(ctx context.Context, l device.Link, a device.Args) (any, error) {
	var data []byte
	switch {
	case a.Has("blob"):
		sha, err := a.String("blob")
		if err != nil {
			return nil, err
		}
		rc, _, err := l.Blob(sha)
		if err != nil {
			return nil, err
		}
		data, err = io.ReadAll(rc)
		rc.Close()
		if err != nil {
			return nil, err
		}
	case a.Has("file"):
		p, err := a.String("file")
		if err != nil {
			return nil, err
		}
		if data, err = os.ReadFile(p); err != nil {
			return nil, err
		}
	default:
		return nil, fmt.Errorf("push needs blob or file")
	}
	if len(data) == 0 || len(data) > SlotBMax {
		return nil, fmt.Errorf("image size %d not in 1..%d", len(data), SlotBMax)
	}
	unverified, _ := a["unverified"].(bool)
	prov, err := checkProvenance(data, unverified, newGithubBase())
	if err != nil {
		return nil, err
	}
	res, err := d.upload(ctx, l, a, data)
	if err != nil {
		return res, err
	}
	return withProvenance(res, prov), nil
}

// TrialSeconds: a slot B boot of a 64-bit image is a 10 minute trial (the image's own guard resets it into the golden
// slot A). The 32-bit kernel has no such limit; its slot line prints the length with 0x, the 64-bit one without. A boot
// whose slot line never arrived counts as a trial too: the line was lost from one boot record in about eighty
// (2026-12-22, boot 5470), and a guard that then sees no trial lets a long push run into the reset.
func (d *Driver) TrialSeconds(slot string) int {
	if slot == "A" || d.endless.Load() {
		return 0
	}
	return 600
}

// resetCheck returns a function that reports an error once a new boot has started since this call. A push that goes
// on after a reset (the slot B trial watchdog ends a long push) writes the rest of the image into the next boot --
// golden's early boot -- and stops it there: the phone then resets every 13 s for as long as the push keeps sending
// (2026-12-22, boots 5385-5440; the same fault as the file upload of 2026-12-21). Call it before every write.
func (d *Driver) resetCheck(l device.Link) func() error {
	m := l.Mark()
	return func() error {
		lines := l.LinesSince(m, 100000)
		for _, ln := range lines {
			if d.BootStart(ln) {
				return fmt.Errorf("the phone reset during the push (a new boot started): stopped, nothing more sent")
			}
		}
		m += device.Mark(len(lines))
		return nil
	}
}

// upload sends a checked image to slot B (delta or full) and, by default, reboots into it.
func (d *Driver) upload(ctx context.Context, l device.Link, a device.Args, data []byte) (any, error) {
	reboot := true
	if v, ok := a["reboot"].(bool); ok {
		reboot = v
	}
	mode := "auto"
	if v, ok := a["mode"].(string); ok && v != "" {
		mode = v
	}
	switch mode {
	case "auto", "delta":
		res, err := d.pushDelta(ctx, l, data, reboot)
		if err != errNoDelta || mode == "delta" {
			return res, err
		}
		// an image without the delta commands: the whole image, as before
	case "full":
	default:
		return nil, fmt.Errorf("mode must be auto, full or delta")
	}
	sum := WordSum(data)
	reset := d.resetCheck(l)
	m := l.Mark()
	t0 := time.Now()
	if err := l.Write(ctx, cmd9('U', uint32(len(data)), sum)); err != nil {
		return nil, err
	}
	const chunk = 16384
	for off := 0; off < len(data); off += chunk {
		end := min(off+chunk, len(data))
		if err := reset(); err != nil {
			return nil, err
		}
		if err := l.Write(ctx, data[off:end]); err != nil {
			return nil, fmt.Errorf("upload write at %d: %w", off, err)
		}
		l.Progress("send", int64(end), int64(len(data)))
	}
	secs := max(time.Since(t0).Seconds(), 0.001) // KBps must stay finite for JSON
	l.Progress("verify", 0, 1)
	c, cancel := context.WithTimeout(ctx, 120*time.Second)
	defer cancel()
	r, err := l.WaitLine(c, m, reUpload)
	if err != nil {
		return nil, fmt.Errorf("no verdict from the phone: %w", err)
	}
	res := PushResult{Bytes: len(data), Sum: fmt.Sprintf("%08x", sum), PhoneSum: r[3], Seconds: secs, KBps: float64(len(data)) / 1024 / secs}
	if r[1] != "OK" {
		return res, fmt.Errorf("phone says UPLOAD FAILED (len=%s sum=%s)", r[2], r[3])
	}
	if err := reset(); err != nil {
		return res, err
	}
	if reboot {
		if err := l.Write(ctx, []byte{'R'}); err != nil {
			return res, err
		}
		res.Rebooted = true
	}
	return res, nil
}

// Copyright The Phorepoc Authors
// SPDX-License-Identifier: EPL-2.0 OR GPL-2.0-or-later

package phlink

// proc.go -- ps and kill: the phone's processes by kernel id; settime: its clock. They run the image's own ps.exe /
// kill.exe / settime.exe (core src/pheproc) in a short-lived zsh tty, so they need an image with the terminal service and those tools.

import (
	"context"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/Phorepoc/pdk/lib/device"
)

// ProcInfo is one line of ps.
type ProcInfo struct {
	PID      uint32 `json:"pid"`
	Threads  int    `json:"threads"`
	Priority int    `json:"priority"`
	Name     string `json:"name"`
}

var (
	procLine  = regexp.MustCompile(`^\s*(\d+)\s+(\d+)\s+(-?\d+)\s+(\S.*)$`)
	ansiCodes = regexp.MustCompile(`\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][0-9A-Za-z]|\r`)
	safeWord  = regexp.MustCompile(`^[A-Za-z0-9_.\-\[\]]+$`)
)

func procOps() []device.OpSpec {
	return []device.OpSpec{
		{Name: "ps", Capability: "tty",
			Description: "The phone's running processes: {processes:[{pid,threads,priority,name}]} (name = the kernel's full " +
				"name, e.g. SysAp[100058f3]0001). filter = only names containing it. Runs ps.exe in a zsh tty.",
			Params: []device.Param{{Name: "filter", Type: "string", Description: "part of the process name (case-insensitive)"}}},
		{Name: "kill", Capability: "tty",
			Description: "End phone processes by pid or by a part of the name (e.g. sysap). signal = the exit reason " +
				"(default 15; 0 = only check). Returns {output} (kill.exe's messages + exit=N). Runs kill.exe in a zsh tty.",
			Params: []device.Param{{Name: "target", Type: "string", Required: true, Description: "pid(s) or a name part, space separated"},
				{Name: "signal", Type: "int", Description: "signal number (default 15)"}}},
		{Name: "settime", Capability: "tty",
			Description: "Set the phone's clock (UTC + RTC) to the host's time, or to unix (seconds since 1970). The phone " +
				"has no time source without a network. Returns {set, output}. Runs settime.exe in a zsh tty.",
			Params: []device.Param{{Name: "unix", Type: "int", Description: "UTC seconds since 1970 (default: now on the host)"}}},
	}
}

// runCommand runs one shell line in a fresh zsh tty and returns what it printed (between two markers).
func (d *Driver) runCommand(ctx context.Context, l device.Link, line string) (string, error) {
	if _, _, err := d.execTty(ctx, l, "tty_list", device.Args{"start": true}); err != nil {
		return "", err
	}
	r, _, err := d.execTty(ctx, l, "tty_new", device.Args{"shell": "zsh", "cols": 200, "rows": 50})
	if err != nil {
		return "", err
	}
	id := r.(map[string]any)["id"].(int)
	defer d.execTty(context.Background(), l, "tty_kill", device.Args{"id": id})
	// zsh drops what is typed before its first prompt: wait for output first
	for ready := time.Now().Add(60 * time.Second); ; {
		rr, _, err := d.execTty(ctx, l, "tty_read", device.Args{"id": id, "from": 0})
		if err != nil {
			return "", err
		}
		if len(rr.(map[string]any)["text"].(string)) > 0 {
			break
		}
		if time.Now().After(ready) {
			return "", fmt.Errorf("the phone's zsh printed no prompt in 60 s (its first start after a boot takes ~35 s)")
		}
		select {
		case <-ctx.Done():
			return "", ctx.Err()
		case <-time.After(300 * time.Millisecond):
		}
	}
	time.Sleep(300 * time.Millisecond)
	tag := strconv.FormatInt(time.Now().UnixNano()%1000000, 10)
	begin, end := "@@B"+tag+"@@", "@@E"+tag+"@@"
	// the markers are printed by the shell, not echoed with the command line (split so the echo never matches)
	cmd := fmt.Sprintf("echo '@@B''%s@@'; %s; echo '@@E''%s@@'\r", tag, line, tag)
	if _, _, err := d.execTty(ctx, l, "tty_write", device.Args{"id": id, "text": cmd}); err != nil {
		return "", err
	}
	deadline := time.Now().Add(20 * time.Second)
	all, from := "", 0
	for time.Now().Before(deadline) {
		select {
		case <-ctx.Done():
			return "", ctx.Err()
		case <-time.After(400 * time.Millisecond):
		}
		// one answer holds only a part of a long output: go on where the last one ended
		for {
			rr, _, err := d.execTty(ctx, l, "tty_read", device.Args{"id": id, "from": from})
			if err != nil {
				return "", err
			}
			part := rr.(map[string]any)
			if part["text"].(string) == "" {
				break
			}
			all += part["text"].(string)
			from = int(part["next"].(uint32))
		}
		text := ansiCodes.ReplaceAllString(all, "")
		b := strings.LastIndex(text, begin+"\n")
		e := strings.LastIndex(text, end)
		if b >= 0 && e > b {
			return text[b+len(begin)+1 : e], nil
		}
	}
	return "", fmt.Errorf("%q: no answer from the phone's shell in 20 s", line)
}

func parsePs(out string) []ProcInfo {
	procs := []ProcInfo{}
	for _, ln := range strings.Split(out, "\n") {
		m := procLine.FindStringSubmatch(ln)
		if m == nil {
			continue
		}
		pid, _ := strconv.ParseUint(m[1], 10, 32)
		th, _ := strconv.Atoi(m[2])
		pr, _ := strconv.Atoi(m[3])
		procs = append(procs, ProcInfo{PID: uint32(pid), Threads: th, Priority: pr, Name: strings.TrimSpace(m[4])})
	}
	return procs
}

func (d *Driver) execProc(ctx context.Context, l device.Link, op string, a device.Args) (any, bool, error) {
	switch op {
	case "ps":
		f, _ := a["filter"].(string)
		if f != "" && !safeWord.MatchString(f) {
			return nil, true, fmt.Errorf("ps: filter %q: letters, digits, _ . - [ ] only", f)
		}
		out, err := d.runCommand(ctx, l, strings.TrimSpace("ps "+f))
		if err != nil {
			return nil, true, err
		}
		return map[string]any{"processes": parsePs(out)}, true, nil
	case "kill":
		t, err := a.String("target")
		if err != nil {
			return nil, true, err
		}
		words := strings.Fields(t)
		if len(words) == 0 {
			return nil, true, fmt.Errorf("kill: no target")
		}
		for _, w := range words {
			if !safeWord.MatchString(w) {
				return nil, true, fmt.Errorf("kill: target %q: a pid or a name part (letters, digits, _ . - [ ])", w)
			}
		}
		sig, _ := a.UintOr("signal", 32, 15)
		out, err := d.runCommand(ctx, l, fmt.Sprintf("kill.exe -%d %s; echo exit=$?", sig, strings.Join(words, " ")))
		if err != nil {
			return nil, true, err
		}
		return map[string]any{"output": strings.TrimSpace(out)}, true, nil
	case "settime":
		secs, _ := a.UintOr("unix", 64, uint64(time.Now().Unix()))
		out, err := d.runCommand(ctx, l, fmt.Sprintf("settime %d; echo exit=$?", secs))
		if err != nil {
			return nil, true, err
		}
		out = strings.TrimSpace(out)
		if !strings.HasSuffix(out, "exit=0") {
			return nil, true, fmt.Errorf("settime: %s", out)
		}
		return map[string]any{"set": time.Unix(int64(secs), 0).UTC().Format(time.RFC3339), "output": out}, true, nil
	}
	return nil, false, nil
}

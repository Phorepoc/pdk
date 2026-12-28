// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

package core

import (
	"path/filepath"
	"time"

	"context"
	"fmt"
	"github.com/Phorepoc/pdk/lib/device"
	"sort"
	"sync"

	"github.com/Phorepoc/pdk/lib/store"
)

// Manager holds every device's Session.
type Manager struct {
	Store *store.Store
	Bus   *Bus
	// Root: the workspace relative "file" op params resolve against (e.g. build/symbian.img)
	Root string
	// Version and Started describe the running service (health)
	Version string
	Started time.Time

	mu       sync.Mutex
	sessions map[string]*Session
	order    []string
}

func NewManager(st *store.Store) *Manager {
	return &Manager{Store: st, Bus: NewBus(), sessions: map[string]*Session{}}
}

func (m *Manager) Add(s *Session) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if _, ok := m.sessions[s.ID]; ok {
		return fmt.Errorf("duplicate device %q", s.ID)
	}
	m.sessions[s.ID] = s
	m.order = append(m.order, s.ID)
	return nil
}

func (m *Manager) Get(id string) *Session {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.sessions[id]
}

func (m *Manager) All() []*Session {
	m.mu.Lock()
	defer m.mu.Unlock()
	ids := append([]string{}, m.order...)
	sort.Strings(ids)
	var out []*Session
	for _, id := range ids {
		out = append(out, m.sessions[id])
	}
	return out
}

// Run starts every session; returns when ctx ends and all have stopped.
func (m *Manager) Run(ctx context.Context) {
	var wg sync.WaitGroup
	for _, s := range m.All() {
		wg.Add(1)
		go func(s *Session) {
			defer wg.Done()
			s.Run(ctx)
		}(s)
	}
	wg.Wait()
}

// Exec runs an op for any front end (REST, MCP, the CLI). File params resolve against the workspace root. Device ops are
// detached from the caller's cancellation (a closed browser tab must not abort an upload half way); only wait_for
// follows the caller.
func (m *Manager) Exec(ctx context.Context, ss *Session, caller, op string, args device.Args) (any, error) {
	if args == nil {
		args = device.Args{}
	}
	for _, p := range ss.Ops() {
		if p.Name != op {
			continue
		}
		for _, prm := range p.Params {
			if prm.Type == "file" {
				if v, ok := args[prm.Name].(string); ok && v != "" && !filepath.IsAbs(v) && m.Root != "" {
					args[prm.Name] = filepath.Join(m.Root, v)
				}
			}
		}
	}
	if caller == QuietCaller {
		// a live frame is worth nothing late: give up quickly (e.g. while a push holds the link)
		c, cancel := context.WithTimeout(ctx, 8*time.Second)
		defer cancel()
		ctx = c
	} else if op != "wait_for" {
		limit := 15 * time.Minute
		if op == "fs_write" || op == "push" {
			// as long as the bytes take: every step has a limit of its own (a write that stalls, a missing answer), and
			// the cancel op ends it. 145 MB at the 0.12 MB/s of a slow link are 20 minutes.
			limit = 12 * time.Hour
		}
		c, cancel := context.WithTimeout(context.WithoutCancel(ctx), limit)
		defer cancel()
		ctx = c
	}
	// op wait=<pattern> on an op that reboots: after it, wait for the new boot (outside the op lock, so the live view
	// and the rest keep working) and return its report with the op's result
	wait, hasWait := args["wait"].(string)
	waitS, _ := args.UintOr("wait_timeout_s", 32, 240)
	delete(args, "wait")
	delete(args, "wait_timeout_s")
	before := ss.Health().Boot
	res, err := ss.Exec(ctx, caller, op, args)
	if err == nil && (op == "rearm" || op == "push" && args["reboot"] != false) {
		var retries int
		res, retries, err = m.rearmVerified(ctx, ss, caller, op, args, before, res)
		if retries > 0 {
			res = map[string]any{"result": res, "rearm_retries": retries}
		}
		before = ss.Health().Boot - 1
	}
	// a screenshot can miss its slot while the link is busy: try again a couple of times before failing the caller
	for i := 0; err != nil && op == "screenshot" && caller != QuietCaller && i < 2 && ctx.Err() == nil; i++ {
		time.Sleep(400 * time.Millisecond)
		res, err = ss.Exec(ctx, caller, op, args)
	}
	if err != nil || !hasWait || wait == "" {
		return res, err
	}
	pat := wait
	if pat == "." {
		pat = ""
	}
	rep, werr := ss.Exec(ctx, caller, "wait_boot", device.Args{"after": before, "pattern": pat, "timeout_s": waitS})
	return map[string]any{"result": res, "boot": rep}, werr
}

// HealthReport: the service and every device.
type HealthReport struct {
	OK      bool     `json:"ok"`
	Version string   `json:"version"`
	Uptime  float64  `json:"uptime_s"`
	Dropped int64    `json:"bus_dropped"`
	Devices []Health `json:"devices"`
}

// Health: ok = every device connected.
func (m *Manager) Health() HealthReport {
	h := HealthReport{OK: true, Version: m.Version, Uptime: time.Since(m.Started).Seconds(), Dropped: m.Bus.Dropped.Load()}
	for _, ss := range m.All() {
		dh := ss.Health()
		if dh.State != "connected" {
			h.OK = false
		}
		h.Devices = append(h.Devices, dh)
	}
	return h
}

// rearmTries: re-arms sent in all when the phone keeps coming back on slot A.
const rearmTries = 3

// rearmSlotWait: how long a re-arm waits for the new boot to name its slot (a boot prints it within seconds).
var rearmSlotWait = 150 * time.Second

// slotGrace: how long the new boot, once it is there, is given to name its slot. An image that never prints the line
// (its early log was lost: see quickReopen) otherwise held every push, re-arm and reboot for the whole
// rearmSlotWait: the op came back two and a half minutes after the boot was up (2026-12-23, v0.24.13).
var slotGrace = 20 * time.Second

// rearmVerified checks where a re-arm landed. The phone answers a re-arm (phlink 'B') before it resets, so the answer
// cannot tell whether U-Boot then started slot B: now and then (3 of ~25 re-arms in the boot history) the phone said
// r=0 and came back on slot A all the same, and the next re-arm worked. A boot on slot A after a re-arm is re-armed
// again, up to rearmTries in all. Returns the op's last result and the number of extra re-arms.
// A push that reboots arms slot B the same way (and was seen landing on slot A too, boot 4329): it is checked alike,
// its retries are plain re-arms (the image is already written).
func (m *Manager) rearmVerified(ctx context.Context, ss *Session, caller, op string, args device.Args, before int64,
	res any) (any, int, error) {
	if op != "rearm" {
		args = device.Args{}
	}
	for try := 1; ; try++ {
		slot, err := waitSlot(ctx, ss, before, rearmSlotWait)
		if err != nil || slot != "A" || try >= rearmTries {
			if err == nil && slot == "A" {
				return res, try - 1, fmt.Errorf("re-armed %d times, the phone came back on slot A each time", try)
			}
			return res, try - 1, nil // (no slot line in time: the boot is reported by the caller's wait)
		}
		ss.event(device.Event{Kind: "rearm.retry", Data: map[string]any{"slot_a_boot": ss.Health().Boot, "try": try + 1}})
		before = ss.Health().Boot
		if res, err = ss.Exec(ctx, caller, "rearm", args); err != nil {
			return res, try, err
		}
	}
}

// waitSlot waits for the first boot after `after` to report its slot ("A" or "B").
func waitSlot(ctx context.Context, ss *Session, after int64, limit time.Duration) (string, error) {
	deadline := time.Now().Add(limit)
	var seen time.Time // when the new boot was first there
	for {
		h := ss.Health()
		if h.Boot > after && h.Slot != "" {
			return h.Slot, nil
		}
		if h.Boot > after {
			if seen.IsZero() {
				seen = time.Now()
			} else if time.Since(seen) > slotGrace {
				return "", fmt.Errorf("boot #%d named no slot within %s", h.Boot, slotGrace)
			}
		}
		if time.Now().After(deadline) {
			return "", fmt.Errorf("no slot line within %s", limit)
		}
		select {
		case <-ctx.Done():
			return "", ctx.Err()
		case <-time.After(250 * time.Millisecond):
		}
	}
}

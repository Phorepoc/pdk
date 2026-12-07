// Copyright The Phorepoc Authors
// SPDX-License-Identifier: Apache-2.0

package mcp

import (
	"testing"

	"github.com/Phorepoc/pdk/lib/device"
)

// Two device types with one op: the tool takes both param sets; required only where both require it.
func TestMergeOpSpec(t *testing.T) {
	a := device.OpSpec{Name: "fs_write", Params: []device.Param{
		{Name: "path", Required: true}, {Name: "blob"}, {Name: "text"}}}
	b := device.OpSpec{Name: "fs_write", Params: []device.Param{
		{Name: "path", Required: true}, {Name: "data_b64", Required: true}, {Name: "offset"}}}
	m := mergeOpSpec(a, b)
	got := map[string]bool{}
	for _, p := range m.Params {
		got[p.Name] = p.Required
	}
	want := map[string]bool{"path": true, "blob": false, "text": false, "data_b64": false, "offset": false}
	if len(got) != len(want) {
		t.Fatalf("params %v, want %v", got, want)
	}
	for k, v := range want {
		if r, ok := got[k]; !ok || r != v {
			t.Errorf("%s: required %v (present %v), want %v", k, r, ok, v)
		}
	}
}

// Waits beyond what a client without progress notifications waits for are capped; shorter ones are kept.
func TestCapWaits(t *testing.T) {
	m := map[string]any{"timeout_s": float64(800), "wait_timeout_s": float64(60)}
	capWaits(m)
	if m["timeout_s"] != float64(mcpMaxWait) || m["wait_timeout_s"] != float64(60) {
		t.Fatalf("got %v", m)
	}
}

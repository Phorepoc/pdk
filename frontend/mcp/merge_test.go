// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

package mcp

import (
	"strings"
	"testing"

	"github.com/Phorepoc/pdk/lib/device"
)

func TestMergeOpVariants(t *testing.T) {
	vs := []opVariant{
		{"dev-a", device.OpSpec{Name: "threads", Description: "dump", Params: []device.Param{
			{Name: "symbols", Type: "file"}, {Name: "filter", Type: "string"}}}},
		{"dev-b", device.OpSpec{Name: "threads", Description: "dump (b)", Params: []device.Param{
			{Name: "wait_s", Type: "int", Required: true}}}},
	}
	props, req, desc := mergeOpVariants(vs, 3)
	for _, n := range []string{"symbols", "filter", "wait_s"} {
		if _, ok := props[n]; !ok {
			t.Fatalf("missing %s", n)
		}
	}
	if d := props["wait_s"].(map[string]any)["description"].(string); !strings.Contains(d, "only: dev-b") {
		t.Fatalf("wait_s description %q", d)
	}
	if len(req) != 0 {
		t.Fatalf("required %v: wait_s is required by one variant only", req)
	}
	if !strings.Contains(desc, "dev-a: dump") || !strings.Contains(desc, "dev-b: dump (b)") || !strings.Contains(desc, "Devices: dev-a, dev-b") {
		t.Fatalf("description %q", desc)
	}
}

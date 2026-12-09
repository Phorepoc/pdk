// Copyright The Phorepoc Authors
// SPDX-License-Identifier: AGPL-3.0-only

package main

import (
	"context"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

// Self-upgrade: a new build dropped next to the running exe as <name>.next<ext> (e.g. phonelab.next.exe) replaces the
// service without anyone stopping or starting it -- a deploy is a file copy. The watcher sees the file, the service
// shuts down (the link and the listen port are released), moves itself aside to <name>.old<ext> (Windows lets a
// running exe be renamed, not overwritten), moves the new build into its place and starts it with the same arguments.

// upgradePaths: the running exe, the drop-in name and the moved-aside name.
func upgradePaths() (self, next, old string, err error) {
	self, err = os.Executable()
	if err != nil {
		return
	}
	ext := filepath.Ext(self)
	base := strings.TrimSuffix(self, ext)
	return self, base + ".next" + ext, base + ".old" + ext, nil
}

// watchUpgrade calls stop once a complete new build is waiting (its size steady over two polls, so a copy in progress
// is not taken) and reports it through the returned flag.
func watchUpgrade(ctx context.Context, stop func()) *bool {
	pending := new(bool)
	_, next, old, err := upgradePaths()
	if err != nil {
		log.Printf("upgrade: %v (self-upgrade off)", err)
		return pending
	}
	os.Remove(old) // the previous build, once its process is gone
	go func() {
		var last int64 = -1
		for {
			select {
			case <-ctx.Done():
				return
			case <-time.After(2 * time.Second):
			}
			fi, err := os.Stat(next)
			if err != nil || fi.Size() == 0 {
				last = -1
				continue
			}
			if fi.Size() != last {
				last = fi.Size()
				continue
			}
			log.Printf("upgrade: new build %s (%d bytes), restarting into it", next, fi.Size())
			*pending = true
			stop()
			return
		}
	}()
	return pending
}

// doUpgrade swaps the builds and starts the new one. On any failure the old build is put back and started again, so
// the service never stays down.
func doUpgrade() {
	self, next, old, err := upgradePaths()
	if err != nil {
		log.Printf("upgrade: %v", err)
		return
	}
	time.Sleep(time.Second) // the serial port's close settles
	os.Remove(old)
	if err := os.Rename(self, old); err != nil {
		log.Printf("upgrade: move aside: %v (staying on this build)", err)
		os.Rename(next, next+".failed")
		relaunch(self)
		return
	}
	if err := os.Rename(next, self); err != nil {
		log.Printf("upgrade: move in: %v (back to the old build)", err)
		os.Rename(old, self)
		os.Rename(next, next+".failed")
	}
	relaunch(self)
}

func relaunch(exe string) {
	cmd := exec.Command(exe, os.Args[1:]...)
	cmd.Dir, _ = os.Getwd()
	if err := cmd.Start(); err != nil {
		log.Printf("upgrade: start %s: %v", exe, err)
		return
	}
	log.Printf("upgrade: started pid %d", cmd.Process.Pid)
}

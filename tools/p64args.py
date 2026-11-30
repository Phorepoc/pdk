#!/usr/bin/env python3
# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
"""p64args.py -- the p64rom.py args file of a 64-bit ROM whose file list is a released 32-bit ROM's.

    p64args.py <romls list> <extract dir> <out.args> [--case <recipe args>] [--nga] [--record <build.txt>]
               [--devices <out>] [--plugins <dir>]

<romls list> and <extract dir> are romls.py's listing and --extract of the released 32-bit ROM. Data files keep the
release's bytes; images are named by the 64-bit image p64rom.py takes for them (its source leaf name):
  * the GUI ROM's slots: EWSRV.EXE = wserv.exe (the graphical window server, not the text one) and ECONS.DLL =
    econswserv.dll (x32_rom_args.py TEXT_SHELL);
  * --nga (a board whose ROM is NGA): the NGA twins under the plain names (x32_rom_args.py NGA_TWINS: rom_as);
  * estart.exe = e32strt.exe (the SSM ROM's);
  * without --nga (a classic ROM), the standard render-stage plug-in 2001b70b (its registration from --plugins) in
    place of the NGA release's 10286378, a wsini with the log lines only (no screen modes, no startup line), and no
    ECOM registrations of the ALF server's plug-ins (alf*.rsc, tfxsrvplugin.rsc: there is no ALF server).
The release's 124-byte sys/bin .ldd/.pdd entries are its built-in devices: left out, listed in --devices (the kernel
links those). --record replaces the release's resource/versions/build.txt with this build's (p64record.sh). Path case
comes from --case (the 32-bit recipe's args) where it names the path, else the listing's lower case.
"""
import argparse
import os

# x32_rom_args.py NGA_TWINS -> the twin image the NGA ROM stages under the plain name (registry rom= / rom_as=)
NGA_TWINS = {"wserv.exe": "wserv_nga.exe", "ws32.dll": "ws32_nga.dll", "wsgraphicdrawer.dll": "wsgraphicdrawer_nga.dll",
             "remotegc.dll": "remotegc_nga.dll", "sgresource.dll": "sgresource_nga.dll",
             "surfaceupdateclient.dll": "surfaceupdateclient_nga.dll", "bitgdi.dll": "bitgdi_nga.dll"}
# a classic (non-NGA) ROM from an NGA release: the standard render-stage plug-in is the non-NGA one (registry
# wsstdplugin, 2001b70b) in place of the NGA one (wsstdplugin_nga, 10286378); its ECOM registration from --plugins
CLASSIC_STAGE = ("10286378", "2001b70b")
# the GUI ROM's text-shell slots (x32_rom_args.py TEXT_SHELL)
SLOTS = {"ewsrv.exe": "wserv.exe", "econs.dll": "econswserv.dll", "estart.exe": "e32strt.exe"}


def is_alf_plugin(leaf):
    """an ECOM registration whose implementation needs the ALF server (NGA only)"""
    n = leaf.lower()
    return n.endswith(".rsc") and (n.startswith("alf") or n == "tfxsrvplugin.rsc")


def key(z):
    return z.replace("\\", "/").lower()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("listing")
    ap.add_argument("extract")
    ap.add_argument("out")
    ap.add_argument("--case")
    ap.add_argument("--nga", action="store_true")
    ap.add_argument("--record")
    ap.add_argument("--devices")
    ap.add_argument("--plugins", help="the 64-bit build's ECOM registrations (a classic ROM's 2001b70b.rsc)")
    a = ap.parse_args()
    case = {}
    if a.case:
        lines = open(a.case, encoding="utf-8").read().split("\n")
        for i, l in enumerate(lines[:-1]):
            if l in ("--data", "--xip"):
                z = lines[i + 1].split("=", 1)[0]
                case[key(z)] = z
    out, devs, nd, record_done = [], [], 0, False
    for l in open(a.listing, encoding="utf-8"):
        if not l.strip():
            continue
        p, size = l.rstrip("\n").split("\t")
        z = case.get(p, p.replace("/", "\\"))
        leaf = p.split("/")[-1]
        if p.startswith("sys/bin/") and leaf.endswith((".ldd", ".pdd")) and int(size) == 124:
            devs.append(z)
            continue
        if not a.nga and leaf.startswith(CLASSIC_STAGE[0] + "."):
            new = CLASSIC_STAGE[1] + leaf[len(CLASSIC_STAGE[0]):]
            if p.startswith("sys/bin/"):
                out += ["--xip", z[:-len(leaf)] + new + "=" + new]
                continue
            if a.plugins and p.startswith("resource/plugins/"):
                out += ["--data", z[:-len(leaf)] + new + "=" + os.path.join(a.plugins, new)]
                nd += 1
                continue
        if p.startswith("sys/bin/"):
            src = SLOTS.get(leaf, leaf)
            if a.nga:
                src = NGA_TWINS.get(src, src)
            out += ["--xip", z + "=" + src]
            continue
        if not a.nga and p.startswith("resource/plugins/") and is_alf_plugin(leaf):
            # a classic ROM has no ALF server: its ECOM plug-ins (the transition server tfxsrvplugin, the alf*
            # render stage / widgets / hints) stay unregistered. Their ALF client calls are link stubs
            # (User::Invariant): the skin server's merge loads tfxsrvplugin and panics USER 0 in its Connect
            continue
        data = os.path.join(a.extract, p)
        if not a.nga and p == "system/data/wsini.ini":
            # a classic ROM: the classic window server's wsini is the log lines only. The NGA release's screen modes
            # (SCR_ROTATION2 90) need a screen driver offering 90 degrees, which the HAL's single mode does not.
            data = os.path.join(os.path.dirname(os.path.abspath(a.out)), "wsini_classic.ini")
            open(data, "wb").write("﻿logenable 1\r\nlog rd\r\n".encode("utf-16-le"))
        if a.record and p == "resource/versions/build.txt":
            data, record_done = a.record, True
        out += ["--data", z + "=" + data]
        nd += 1
    if a.record and not record_done:
        out += ["--data", "resource\\versions\\build.txt=" + a.record]
    open(a.out, "w", newline="\n").write("\n".join(out) + "\n")
    if a.devices:
        open(a.devices, "w", newline="\n").write("\n".join(devs) + "\n")
    print("p64args: %d images, %d data files, %d built-in devices%s" % (
        len(out) // 2 - nd, nd, len(devs), " (NGA twins)" if a.nga else ""))


if __name__ == "__main__":
    main()

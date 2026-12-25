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
  * estart.exe = e32strt.exe (the SSM ROM's); ssmtest.exe = the SSM_TEST component (default wlanjoin, as the 32-bit recipe);
  * without --nga (a classic ROM), the standard render-stage plug-in 2001b70b (its registration from --plugins) in
    place of the NGA release's 10286378, a wsini with the log lines only (no screen modes, no startup line), and no
    ECOM registrations of the ALF server's plug-ins (alf*.rsc, tfxsrvplugin.rsc: there is no ALF server).
The release's 124-byte sys/bin .ldd/.pdd entries are its built-in devices: left out, listed in --devices (the kernel
links those). --record replaces the release's resource/versions/build.txt with this build's (p64record.sh). Path case
comes from --case (romls.py --names, or the 32-bit recipe's args) where it names the path, else the listing's lower case.
"""
import argparse
import os
import re

# x32_rom_args.py NGA_TWINS -> the twin image the NGA ROM stages under the plain name (registry rom= / rom_as=)
NGA_TWINS = {"wserv.exe": "wserv_nga.exe", "ws32.dll": "ws32_nga.dll", "wsgraphicdrawer.dll": "wsgraphicdrawer_nga.dll",
             "remotegc.dll": "remotegc_nga.dll", "sgresource.dll": "sgresource_nga.dll",
             "surfaceupdateclient.dll": "surfaceupdateclient_nga.dll", "bitgdi.dll": "bitgdi_nga.dll",
             # the real Alfred/Hitchcock clients (registry alf=2, rom_as): the release is ALF=s2 (x32_rom_args.py ALF_LV 2
             # stages them in place of the null clients). lp64link links every importer against these twins.
             "alfclient.dll": "alfclient_real.dll", "alfdecoderserverclient.dll": "alfdecoderserverclient_real.dll",
             "goommonitor.dll": "goommonitor_real.dll", "libEGL.dll": "libEGL_alf.dll",
             "gfxtransadapter.dll": "gfxtransadapter_alf.dll", "sflibopenvgrefimpl.dll": "sflibopenvgrefimpl_alf.dll"}
# the NGA_TWINS entries that import the ALF server itself (hitchcock.dll, alfappservercore.dll)
ALF_TWIN_KEYS = ("alfclient.dll", "alfdecoderserverclient.dll")
# a classic (non-NGA) ROM from an NGA release: the standard render-stage plug-in is the non-NGA one (registry
# wsstdplugin, 2001b70b) in place of the NGA one (wsstdplugin_nga, 10286378); its ECOM registration from --plugins
CLASSIC_STAGE = ("10286378", "2001b70b")
# the GUI ROM's text-shell slots (x32_rom_args.py TEXT_SHELL)
SLOTS = {"ewsrv.exe": "wserv.exe", "econs.dll": "econswserv.dll", "estart.exe": "e32strt.exe"}
# ssmtest.exe = the boot test the SSM's non-critical list starts: the 32-bit recipe stages the SSM_TEST component under
# that name (x32_rom_args.py; the board recipes default it to wlanjoin), so the 64-bit ROM does too
SLOTS["ssmtest.exe"] = os.environ.get("SSM_TEST", "wlanjoin") + ".exe"
# images the registry stages under another name (core registry rom_as=): ADM.exe = pheadm
SLOTS["adm.exe"] = "pheadm.exe"


def classic_wsini(raw):
    """The NGA release's wsini.ini (UTF-16) for the classic window server. Kept: the log lines, the key-click plug-in,
    screen mode 1 (size, twips, S60 style + softkey location), the fader (ABSOLUTEFADING, FADER, [EXTENDEDFADER]).
    Dropped: screen mode 2 and the hardware-state keys that switch to it (SCR_ROTATION2 90 needs a screen driver
    offering 90 degrees, the HAL's single mode does not), the Alfred chain (ALFRED: lines, [alf], [compositor]: no
    ALF server). The CLASSIC: chain becomes the classic window server's own (as make_phorepoc_rom.sh writes for a
    classic 32-bit ROM): PLUGINS FLICKERBUFFER STD EXTENDEDFADER, no RENDERSTAGES. A log-lines-only wsini (the first
    64-bit ROMs) loses the fader and the screen style: the home screen's alpha-drawn content stayed white."""
    text = raw.decode("utf-16")
    out, skip_id = [], False
    for line in text.replace("\r\n", "\n").split("\n"):
        s = line.strip()
        if skip_id:
            skip_id = False
            if s.upper().startswith("ID "):
                continue
        u = s.upper()
        if u in ("[ALF]", "[COMPOSITOR]"):
            skip_id = True
            continue
        if u.startswith("ALFRED:") or u.startswith("S60_HWSTATE_") or re.match(r"(S60_)?SCR_\w*2$", u.split(" ")[0]):
            continue
        if u.startswith("CLASSIC:"):
            if u.split()[1] == "PLUGINS":
                out.append("PLUGINS FLICKERBUFFER STD EXTENDEDFADER")
            continue
        out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return ("﻿" + "\r\n".join(o.lstrip("﻿") for o in out) + "\r\n").encode("utf-16-le")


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
    twins = {k.lower(): v for k, v in NGA_TWINS.items()}
    if "sys/bin/hitchcock.dll" not in open(a.listing, encoding="utf-8").read().lower():
        # an NGA ROM without the ALF server (the PC's): the real Alfred/Hitchcock clients import hitchcock.dll and
        # alfappservercore.dll, so the listing's null ALF clients stay (a FOTA notifier pulls alfclient.dll in)
        for k in ALF_TWIN_KEYS:
            twins.pop(k, None)
    for l in open(a.listing, encoding="utf-8"):
        if not l.strip():
            continue
        p, size = l.rstrip("\n").split("\t")
        z = case.get(p, p.replace("/", "\\"))
        leaf = p.split("/")[-1]
        if p.startswith("sys/bin/") and leaf.endswith((".ldd", ".pdd")) and int(size) == 124:
            devs.append(z)
            continue
        if p.startswith("sys/bin/") and leaf.lower().endswith("_sop64.dll"):
            # core's SoP64 twins (registry _SOP64TWIN): 32-bit ARM images for a 64-bit image's 32-bit library set,
            # staged by SoP64's prepare recipe under sop64in32; a 32-bit release lists them, a 64-bit ROM has none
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
                src = twins.get(src.lower(), src)
            out += ["--xip", z + "=" + src]
            continue
        if not a.nga and p.startswith("resource/plugins/") and is_alf_plugin(leaf):
            # a classic ROM has no ALF server: its ECOM plug-ins (the transition server tfxsrvplugin, the alf*
            # render stage / widgets / hints) stay unregistered. Their ALF client calls are link stubs
            # (User::Invariant): the skin server's merge loads tfxsrvplugin and panics USER 0 in its Connect
            continue
        data = os.path.join(a.extract, p)
        if not a.nga and p == "system/data/wsini.ini":
            # a classic ROM: the release's wsini made classic (classic_wsini)
            out_ini = os.path.join(os.path.dirname(os.path.abspath(a.out)), "wsini_classic.ini")
            open(out_ini, "wb").write(classic_wsini(open(data, "rb").read()))
            data = out_ini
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

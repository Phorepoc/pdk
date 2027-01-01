# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""zdata_gen -- ROM data files straight from the packages' bld.inf PRJ_EXPORTS.

A bld.inf export whose destination is on the Z: drive (`z:/private/...`, or the equivalent
`/epoc32/data/z/...`) is ROM *data*: suite XML, layout templates, central-repository
initialisation files, the MCS menu content... A real image build picks them up from
/epoc32/data/z via the .iby files; here the bld.inf is the single source of truth.

    python3 tools/zdata_gen.py            # -> BUILD/zdata-gen/manifest.txt  (`<rom path>=<host path>` lines)

x32_rom_args.py / gui_rom_args.py add the manifest to the ROM. Host paths point INTO the source tree
(nothing is copied). Packages = PACKAGES below (paths relative to SYMBIAN/symbian-2010).
Later packages / later lines win on a duplicate ROM path (bld.inf variants export alternatives
to the same destination under #ifdef -- the preprocessor has already picked one).
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "emitter"))
from paths import BUILD, resolve  # noqa: E402
import epoc32_export as EX  # noqa: E402

# the real launcher (matrixmenu, RCL_3) and its data source (Menu Content Service)
PACKAGES = [
    "../symbian-rcl3/oss.FCL.sf.app.homescreen/menufw",
    "../symbian-rcl3/oss.FCL.sf.mw.homescreensrv/menucontentsrv",
    "../symbian-rcl3/oss.FCL.sf.mw.homescreensrv/homescreensrv_plat/sapi_menucontent",
    # real S60 applications: DBMS policy files etc.
    "../symbian-rcl3/oss.FCL.sf.app.organizer/notepad",
    # the time-zone server's zone database (tzdb.dbz) + its DBMS policy
    "../symbian-rcl3/oss.FCL.sf.mw.appsupport/tzservices",
    # ... replaced by S60's: S60 Clock's own tzdb.dbz, whose zone ids match the S60
    # timezones.rsc Clock ships (London = 2800; Symbian's tzloc/tzdb say 2592). Later wins.
    "../symbian-rcl3/oss.FCL.sf.app.organizer/clock2/clockui/uilayer/group",
    # the comms stack's configuration: c32start.ini, the root server's .cmi files (which
    # CPMs = threads to load), ESOCK's .esk protocol lists + tcpip.ini, the Ethernet NIF's ini
    "oss.FCL.sf.os.commsfw/commsprocess/commsrootserverconfig/etc",
    "oss.FCL.sf.os.commsfw/datacommsserver/esockserver/etc",
    "oss.FCL.sf.os.commsfw/serialserver/c32serialserverconfig",
    "oss.FCL.sf.os.networkingsrv/networkprotocols/tcpipv4v6prt/data",
    "oss.FCL.sf.os.networkingsrv/networkcontrol/ipnetworklayer/addressinfohook",
    "oss.FCL.sf.os.networkingsrv/networkprotocols/ipeventnotifier",   # ip.ipeventnotifier.esk (the DHCP unicast translator)
    "oss.FCL.sf.os.networkingsrv/linklayerprotocols/ethernetnif",
    # CED's mesh preface (z:\system\data\meshpreface1.cfg): the tier / MCPR / CPR records CommsDat
    # needs (this ESOCK finds its providers through them, not through .esk files)
    "oss.FCL.sf.os.commsfw/commsfwtools/preparedefaultcommsdatabase/Tools/ced/group",
    # the crypto SPI's plug-in list (z:\resource\cryptospi\plug-ins.txt): cryptospisetup publishes the
    # plug-in characteristics from it; without it every SPI user (the DRM rights server) fails
    "oss.FCL.sf.os.security/crypto/weakcryptospi/group",
    # ETel as a comms root-server CPM: etel.cmi
    "oss.FCL.sf.os.cellularsrv/telephonyserver/etelserverandcore/data",
    # the SMS/WAP protocols' ESKs for ESOCK's SmsWap worker: without a protocol behind it, the
    # ESock_SmsWap <-> ESock_Main bind never completed and sat out the root server's 60 s job timeout
    "oss.FCL.sf.os.cellularsrv/smsprotocols/smsstack/smsprot/Group",
    "oss.FCL.sf.os.cellularsrv/smsprotocols/smsstack/wapprot/Group",
    # the DOS server's DSY choice (z:/private/101f6efa/dosserver.ini -> CommonDSY.dll); exported
    # to the ARM target's release tree, /epoc32/release/armv5/urel/z/, as a device ROM build takes it
    "oss.FCL.sf.os.devicesrv/dosservices/commondsy",
    # the S^3 widget homescreen: the 360x640 touch configuration ONLY (idlehomescreen/data/group
    # includes vga_tch too, exporting to the same Z: paths), and the homescreen services' own data
    "../symbian-rcl3/oss.FCL.sf.app.homescreen/idlehomescreen/data/qhd_tch",
    "../symbian-rcl3/oss.FCL.sf.app.homescreen/idlehomescreen/widgetmanager",
    "../symbian-rcl3/oss.FCL.sf.app.homescreen/idlehomescreen/xmluirendering",
    "../symbian-rcl3/oss.FCL.sf.mw.homescreensrv/homescreenpluginsrv",
    "../symbian-rcl3/oss.FCL.sf.mw.homescreensrv/idlefw",
    "../symbian-rcl3/oss.FCL.sf.mw.homescreensrv/contentpublishingsrv",
    "../symbian-rcl3/oss.FCL.sf.mw.homescreensrv/contentcontrolsrv",
    # the S60 browser: the favourites DBMS policy (101FD685.SPD), browser/engine data
    "../symbian-rcl3/oss.FCL.sf.mw.web",
    "../symbian-rcl3/oss.FCL.sf.app.webuis",
    # software install: swipolicy.ini (the production policy: self-signed allowed, user capabilities
    # grantable) + the installer UI's data
    "../symbian-rcl3/oss.FCL.sf.mw.appinstall/installationservices/swiconfig",
    "../symbian-rcl3/oss.FCL.sf.mw.appinstall/appinstaller",
    # the SWI root store z:\resource\swicertstore.dat (the release's: Symbian's ACS roots) -- without it
    # CSWICertStore::NewL left -1 and every install stopped there
    "oss.FCL.sf.os.security/cryptoservices/rootcertificates",
    # the Bluetooth stack: the
    # ESock_Bt worker's .cmi (the _399 one: our variant defines SYMBIAN_NON_SEAMLESS_NETWORK_BEARER_MOBILITY) + the
    # bt.bt_v2.esk protocol list, bluetooth_stack.ini (the CoreHCI plug-in), cmdq.ini (the QDP plug-in), the BT
    # registry's DBMS policy. The plug-in choice (corehci_symbian.ini) and the UART (hctl_h5.ini) are OURS: GENERATED
    "oss.FCL.sf.os.bt/bluetoothmgmt/btconfig",
    "oss.FCL.sf.os.bt/bluetooth/btstack",
    "oss.FCL.sf.os.bt/bthci/bthci2/hcicmdq",
    "oss.FCL.sf.os.bt/bluetoothmgmt/btmgr",
    # the S60 Bluetooth engine's data (RCL_3): btrfs.txt, backup_registration.xml, the 10204DA9 settings XML
    "../symbian-rcl3/oss.FCL.sf.mw.btservices/bluetoothengine/bteng",
    # the Context Framework: private\10282BC4\ backup registration, the autorotateui_*.rul
    # rules (ApplicationStateSourcePlugIn exports its .xml as .rul) and each context-source plug-in's Settings\<uid>\*.xml
    "../symbian-rcl3/oss.FCL.sf.mw.appsupport/contextframework/cfw",
    "../symbian-rcl3/oss.FCL.sf.mw.appsupport/contextframework/cfwplugins/ApplicationStateSourcePlugIn",
    "../symbian-rcl3/oss.FCL.sf.mw.appsupport/contextframework/cfwplugins/PSStateSourcePlugIn",
    "../symbian-rcl3/oss.FCL.sf.mw.appsupport/contextframework/cfwplugins/cenrepsourceplugin",
    "../symbian-rcl3/oss.FCL.sf.mw.appsupport/contextframework/cfwplugins/displaysourceplugin",
    "../symbian-rcl3/oss.FCL.sf.mw.appsupport/contextframework/cfwplugins/sensorsourceplugin",
    "../symbian-rcl3/oss.FCL.sf.mw.appsupport/contextframework/cfwplugins/orientationactionplugin",
]
# generated headers the menufw .iby files ship as ROM *data* (menusuites.iby): the hierarchy navigator
# resolves `foldersuite:R_...` localisation keys by parsing the .rsg AT RUNTIME.  (rom path, repo path)
GENERATED = [
    ("resource/apps/foldersuite.rsg", ".epoc32/include/foldersuite.rsg"),
    # ... and icon keys `matrixmenudata:qgn_menu_games` by parsing the .mbg (python3 tools/mbg.py
    # ../symbian-rcl3/oss.FCL.sf.app.homescreen; the .mif files themselves: python3 tools/mif_gen.py --vector
    # baseline/symbian-rcl3/oss.FCL.sf.app.homescreen/menufw/menusuites/foldersuite/group)
    ("resource/apps/gridroot.mbg", ".epoc32/include/gridroot.mbg"),
    ("resource/apps/matrixmenudata.mbg", ".epoc32/include/matrixmenudata.mbg"),
    # the SWI policy: exported by the release only for non-S60 builds -> core's default (config/)
    ("system/data/swipolicy.ini", "config/swi/swipolicy.ini"),
    # the network buffers: more of them than the release gives a GPRS phone (core os/config/commsfw/c32start.ini)
    ("private/101f7988/c32start.ini", "config/commsfw/c32start.ini"),
    # the settings of TCP/IP without the receive window, which the bearer sets (core os/config/commsfw/tcpip.ini)
    ("private/101f7989/esock/tcpip.ini", "config/commsfw/tcpip.ini"),
    # the organizer's alarm tones as WAV data under their release names: the image has no AAC decoder (core os/data/sounds)
    ("data/sounds/digital/clock.aac", "data/sounds/clock.wav"),
    ("data/sounds/digital/alarm.aac", "data/sounds/alarm.wav"),
    # the ringing and alert tones the profiles name (core os/config/cenrep/101F8798.txt)
    *(("data/sounds/digital/%s.wav" % n.capitalize(), "data/sounds/%s.wav" % n) for n in ("marimba", "bell", "message", "email", "chat", "beep")),
    # the start-up animation (core os/src/phebootanim)
    ("resource/phebootanim/bootanim.dat", "data/bootanim/bootanim.dat"),
]
# never from here: SIS stubs (no software installer on the board)
SKIP = ("system/install/",)


def board_zdata():
    """the board's own Z: files: board/zdata.txt in the OS tree (docs/layering.md), one `rom path = OS tree path`
    per line, # comments. A board without one adds nothing."""
    path = resolve("board/zdata.txt")
    if not os.path.isfile(path):
        return []
    out = []
    for line in open(path, encoding="utf-8"):
        line = line.split("#", 1)[0].strip()
        if line:
            rom, _, rel = (t.strip() for t in line.partition("="))
            out.append((rom, rel))
    return out


def _reflow(text):
    """hard-wrapped NOTICE text -> one line per paragraph (the About application wraps each line itself). A line
    that starts with a list marker starts a new paragraph, so does an indented one (except inside a list item: its
    continuation) and the first two lines (a NOTICE's title and copyright); a blank line stays."""
    out, item = [], False
    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if not line.strip():
            if out and out[-1] != "":
                out.append("")
            item = False
            continue
        marker = re.match(r"\s*([-*]|\d+[.)]|[a-z][.)]|\([a-z0-9]+\))\s", raw)
        new = len(out) < 2 or out[-1] == "" or marker or (raw[:1] in (" ", "\t") and not item)
        if new:
            out.append(line.strip())
            item = bool(marker)
        else:
            out[-1] += " " + line.strip()
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) + "\n"


def about_notices():
    """The About application's notices (resource/about/*.txt, read at run time after its own texts): the NOTICE of
    core and of every repository the board is built from (PHOREPOC_ADAPTATIONS order), each naming its licences,
    then every distinct licence text once. A LICENSE that is the EPL-1.0 is left out: the About application already
    carries that text. Generated on every build, so a NOTICE change needs no other edit."""
    from paths import CORE, ADAPTATIONS
    gen = os.path.join(BUILD, "zdata-gen", "about")
    os.makedirs(gen, exist_ok=True)
    for f in os.listdir(gen):
        os.remove(os.path.join(gen, f))
    repos, seen = [], set()
    for r in [CORE] + ADAPTATIONS:
        if os.path.isdir(r) and os.path.realpath(r) not in seen:
            seen.add(os.path.realpath(r))
            repos.append(r)
    texts, out = {}, []                     # licence text -> its title (the first file name it came from)
    for n, r in enumerate(repos):
        name = os.path.basename(os.path.normpath(r))
        notice = os.path.join(r, "NOTICE")
        if not os.path.isfile(notice):
            continue
        body = open(notice, encoding="utf-8", errors="replace").read()
        ldir = os.path.join(r, "LICENSES")
        names = []
        for p in [os.path.join(r, "LICENSE")] + sorted(os.path.join(ldir, f) for f in (os.listdir(ldir) if os.path.isdir(ldir) else [])):
            if not os.path.isfile(p):
                continue
            t = open(p, encoding="utf-8", errors="replace").read().replace("\r\n", "\n").strip() + "\n"
            if "Eclipse Public License - v 1.0" in t[:400]:
                continue
            title = os.path.splitext(os.path.basename(p))[0]
            names.append(texts.setdefault(t, name + " LICENSE" if title == "LICENSE" else title))
        if names:
            body = body.rstrip() + "\n\nLicence texts (at the end of this list): " + ", ".join(dict.fromkeys(names)) + ".\n"
        path = os.path.join(gen, "%02d-%s.txt" % (n, name))
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(_reflow(body))
        out.append(("resource/about/" + os.path.basename(path), path))
    if texts:
        path = os.path.join(gen, "99-licences.txt")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            for t, title in texts.items():
                fh.write("Licence text: " + title + "\n\n" + _reflow(t) + "\n")
        out.append(("resource/about/99-licences.txt", path))
    return out


def zdata(bldinf):
    """yield (src_abs, rom_path) for the Z:-drive exports of one bld.inf."""
    cur_dir, section = os.path.dirname(bldinf), ""
    for ln in EX.preprocessed_lines(bldinf):
        m = re.match(r'^#\s*\d+\s+"([^"]+)"', ln)
        if m:
            f = m.group(1).replace("\\\\", "\\")
            if not f.startswith("<"):
                cur_dir = os.path.dirname(os.path.abspath(f))
            continue
        m = EX.SECTION.match(ln)
        if m:
            section = m.group(1).upper()
            continue
        if section != "EXPORTS":
            continue
        toks = [t.strip('"') for t in re.findall(r'"[^"]*"|\S+', ln)]
        if len(toks) < 2 or toks[0].startswith(":"):
            continue
        dest = toks[1].replace("\\", "/")
        m = re.match(r"^(?:z:/|/?epoc32/data/z/|/?epoc32/release/armv5/urel/z/)(.+)$", dest, re.I)
        if not m:
            continue
        rom = m.group(1)
        src = os.path.normpath(os.path.join(cur_dir, toks[0].replace("\\", "/")))
        if rom.endswith("/"):
            rom += os.path.basename(src)
        if rom.lower().startswith(SKIP):
            continue
        yield src, rom


def main() -> int:
    out, missing = {}, 0
    for pkg in PACKAGES:
        root = os.path.normpath(os.path.join(EX.BASE, pkg))
        for dp, dns, fns in os.walk(root):
            dns.sort(key=str.upper); fns.sort(key=str.upper)   # NTFS order on every file system (see epoc32_export.py)
            dns[:] = [d for d in dns if d.lower() not in ("tsrc", "test", "internal", "help")]
            for fn in fns:
                if fn.lower() != "bld.inf":
                    continue
                for src, rom in zdata(os.path.join(dp, fn)):
                    if not os.path.isfile(src):
                        missing += 1
                        continue
                    out[rom.lower()] = (rom, src)
    for rom, rel in GENERATED + board_zdata():
        if os.path.isfile(resolve(rel)):
            out[rom.lower()] = (rom, resolve(rel))
        else:
            missing += 1
    for rom, path in about_notices():
        out[rom.lower()] = (rom, path)
    gen = os.path.join(BUILD, "zdata-gen")
    os.makedirs(gen, exist_ok=True)
    # an .rsg shipped as data ends its lines CRLF, as Nokia's rcomp wrote them on Windows: the hierarchy navigator's
    # parser (hnmdlocalizationelement.cpp ParseRsgContentL) cuts one character before each LF -- on an LF-only file
    # that is the id's last digit, and every foldersuite_rsc:R_... key showed raw in the menu's Options
    for key, (rom, src) in list(out.items()):
        if rom.lower().endswith(".rsg"):
            with open(src, "rb") as fh:
                data = fh.read().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            crlf = os.path.join(gen, os.path.basename(rom))
            with open(crlf, "wb") as fh:
                fh.write(data)
            out[key] = (rom, crlf)
    with open(os.path.join(gen, "manifest.txt"), "w", newline="\n") as fh:
        for rom, src in sorted(out.values()):
            fh.write(rom.replace("/", "\\") + "=" + os.path.abspath(src).replace("\\", "/") + "\n")
    print(f"zdata: {len(out)} ROM data files ({missing} missing-src) -> {os.path.join(gen, 'manifest.txt')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

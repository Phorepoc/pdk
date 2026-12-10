# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""mif_gen -- build S60 icon files (.mif) with the REAL mifconv.

What the `START EXTENSION s60/mifconv` build step does (the same bld.inf blocks
tools/mbg.py reads for the .mbg headers): run mifconv over the icon list ->
Z:/resource/apps/<target>.mif. mifconv is the release's own tool (the toolchain image carries it with
svgtbinencode on PATH); SVGs are encoded by the shipped svgtbinencode.

Artwork: the platform icon directories (/epoc32/s60/icons) were a separate delivery that is
NOT part of the 2010 open release. What the release does carry is searched in order:
    the component's own dirs, Carbide.ui's Symbian3 + S60 5.0 theme models, the haze/jing
    skin sources
and every icon still missing gets OUR placeholder -- a valid, fully transparent SVG-Tiny
document -- so that every icon id in the generated .mbg resolves to an entry (a missing
.mif makes AknIconUtils::CreateIconL leave KErrNotFound and takes the UI server down).
The per-target report says how many icons are real vs placeholder.

Vector icons need a renderer at run time: the shipped svgtbinencode emits NVG, which
akniconsrv hands to nvgdecoder (-> OpenVG); raw SVG (-X) needs the 110-TU SVGEngine. Both
paths run now, so VECTOR (the real SVG artwork above) is the DEFAULT.
`--bitmap` = the old bitmap-only mode, for a ROM without the VG stack: EVERY icon is OUR
placeholder .bmp (transparent mask; the text cursors are a visible bar), which mifconv packs into
<target>.mbm + a .mif index that akniconsrv serves through plain FBS bitmaps. (Those placeholders
show as grey 8x8 squares wherever an icon is drawn without its mask.)
A bld.inf that #includes another one (Phonebook2/group -> its plug-ins): a SOURCEFILE is resolved
in the INCLUDING dir, so an included block with the same list name picks up the wrong list. Run
mif_gen on the included bld.inf's own dir afterwards (pbk2rclengine/callplugin/sendplugin).

    python3 tools/mif_gen.py                       # avkon2.mif (+ the other AvKon targets)
    python3 tools/mif_gen.py <dir containing bld.inf> ...
    python3 tools/mif_gen.py @$PHOREPOC_CORE/registry/mif_dirs.txt   # a list of dirs
Output: BUILD/icon-gen/<target>.mif  (x32_rom_args.py / gui_rom_args.py stage them into the ROM)
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "emitter"))
from paths import BUILD, OS_ROOT, resolve  # noqa: E402
import mbg as MBG  # noqa: E402
import svgnorm  # noqa: E402
from mmp import _isfile_nocase  # noqa: E402

BASE = MBG.BASE
OUT = os.path.join(BUILD, "icon-gen")
MIFCONV = shutil.which("mifconv") or "mifconv"
# mifconv's Linux path reads EPOCROOT before every SVG it encodes (std::string(getenv("EPOCROOT"))): unset, it throws
# and mifconv stops with "Unknown error". Its SVG temp files go to $EPOCROOT/epoc32/build/s60/icons/temp/tmp/<x>, and it
# only creates the last level: a temp root with the rest made.
if "EPOCROOT" not in os.environ:
    import tempfile
    _root = tempfile.mkdtemp(prefix="mifconv-")
    os.makedirs(os.path.join(_root, "epoc32", "build", "s60", "icons", "temp", "tmp"))
    os.environ["EPOCROOT"] = _root + "/"
SVGTENC = os.path.join(HERE, "svgtenc", "svgtbinencode")   # ours: the release ships the encoder as a binary only
PALETTE = os.path.join(BASE, "oss.FCL.sf.mw.uitools", "uitools_pub", "third_party_bitmap_palette_api",
                       "inc", "ThirdPartyBitmap.pal")   # the S60 256-colour palette (-P)
DEFAULT_DIRS = [os.path.join(BASE, "../symbian-rcl3/oss.FCL.sf.mw.classicui", "uifw", "AvKon", "group"),
                # variatedbitmaps.mif: qgn_prop_link_embd_* (KAvkonVariatedBitmapsFile); psln's General theme view
                # leaves KErrNotFound in activation without it (the view never opened)
                os.path.join(BASE, "../symbian-rcl3/oss.FCL.sf.mw.uiresources", "uigraphics", "VariatedBitmaps", "group")]
ART_DIRS = [
    # OUR status-pane glyphs (core os/tools/statusicons/gen.py): searched first, named by the qgn_stat_* id avkon.rss asks for
    # OUR touch-keypad glyphs (backspace, shift, asterisk): their artwork is not in the 2010 release
    os.path.join(OS_ROOT, "data", "icons", "fep"),
    os.path.join(OS_ROOT, "data", "icons", "status"),
    os.path.join(OS_ROOT, "data", "icons", "status", "tabler"),   # Tabler Icons (MIT), only the files the status indicators use
    os.path.join(OS_ROOT, "data", "icons", "status", "material"),   # Material Symbols (Apache-2.0), Outlined weight 500, mat_<name>.svg
    os.path.join(BASE, "oss.FCL.sftools.dev.ui", "carbideui", "Symbian3", "config", "model"),
    os.path.join(BASE, "oss.FCL.sftools.dev.ui", "carbideui", "com.nokia.tools.theme.s60.50",
                 "config", "model"),
    os.path.join(BASE, "../symbian-rcl3/oss.FCL.sf.mw.uiresources", "skins", "AknSkinContent", "srcdata", "haze"),
    os.path.join(BASE, "../symbian-rcl3/oss.FCL.sf.mw.uiresources", "skins", "AknSkinContent", "srcdata", "jing"),
]
PLACEHOLDER = ('<?xml version="1.0" encoding="UTF-8"?>\n'
               '<!-- OURS: placeholder; this icon\'s artwork is not part of the 2010 open release -->\n'
               '<svg xmlns="http://www.w3.org/2000/svg" version="1.1" baseProfile="tiny" '
               'width="24" height="24" viewBox="0 0 24 24">\n'
               '<rect x="0" y="0" width="24" height="24" fill="none"/>\n</svg>\n')


VECTOR = True

# QsnOtherColors rows 16-18 = the background fade under a popup (AknCapServer's AknEikSgcs.cpp: row 16's intensity = the
# black map, row 17's = the white map, row 18 = the popup colour). The 2010 descriptors carry 16 rows; without the rest the
# server sampled a light colour and faded the screen towards WHITE (maps 128..255). Black map 0, white map ~40 %.
FADE_ROWS = (0x000000, 0x666666, 0x282828)


def add_fade_rows(text: str) -> str:
    """A skin descriptor whose QsnOtherColors table stops before row 16 -> padded with black, then the three fade rows."""
    def pad(m):
        rows = re.findall(r"RGB=0x[0-9a-fA-F]+", m.group(2))
        if len(rows) >= 19:
            # a full table (series60skin has 25 rows): its rows 16-18 are the 2010 design's LIGHT dim
            # (000000/ffffff/6c8eb7 = white map 255 + a blue-grey wash) -> replace them with the dark fade rows
            body = m.group(2)
            hits = list(re.finditer(r"RGB=0x[0-9a-fA-F]+", body))
            for i in (18, 17, 16):
                h = hits[i]
                body = body[:h.start()] + "RGB=0x%06x" % FADE_ROWS[i - 16] + body[h.end():]
            return m.group(1) + body + m.group(3)
        nl = "\r\n" if "\r\n" in m.group(0) else "\n"
        extra = ["RGB=0x000000"] * max(0, 16 - len(rows)) + ["RGB=0x%06x" % c for c in FADE_ROWS[max(0, len(rows) - 16):]]
        return m.group(1) + m.group(2) + "".join("\t" + r + nl for r in extra) + m.group(3)
    return re.sub(r"(COLORTABLE[ \t]+IID=QsnOtherColors[^\n]*\n)((?:[ \t]*(?:RGB=0x[0-9a-fA-F]+|//)[^\n]*\n)+)([ \t]*END)", pad, text)


def bmp24(w: int, h: int, rgb: tuple[int, int, int]) -> bytes:
    """An uncompressed 24-bit BMP of one colour."""
    import struct
    row = bytes(rgb[::-1]) * w
    row += bytes(-len(row) % 4)
    data = row * h
    return (b"BM" + struct.pack("<IHHI", 54 + len(data), 0, 0, 54)
            + struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, len(data), 2835, 2835, 0, 0) + data)


def art_index(extra: list[str]) -> dict[str, str]:
    idx: dict[str, str] = {}
    for d in extra + ART_DIRS:
        if not os.path.isdir(d):
            continue
        for root, _dirs, files in os.walk(d):
            _dirs.sort(key=str.upper); files.sort(key=str.upper)   # NTFS order on every file system (see epoc32_export.py)
            for f in files:
                stem, ext = os.path.splitext(f.lower())
                if ext == ".svg":
                    idx.setdefault(stem, os.path.join(root, f))
    # artwork the release lacks under the name a bld.inf asks for, but carries under a sibling name
    for want, have in ART_ALIASES.items():
        if (want not in idx or want in STAT_ALIASES) and have in idx:
            idx[want] = idx[have]
    return idx


# the browser's app icon (browserng_aif.mif: "-c8,8 qgn_menu_browserng") -> Carbide's
# qgn_menu_browser (without it the "Web" grid item was an empty square)
ART_ALIASES = {"qgn_menu_browserng": "qgn_menu_browser"}

# The status pane's indicator icons (avkon.rss INDICATOR resources): each qgn_stat_* id -> the Tabler Icons outline icon that
# draws it (MIT, pinned tag in core os/data/icons/status/README.md; 24 grid, 2 px round stroke, the Etesian line style).
# Unlike ART_ALIASES these REPLACE the Carbide art of the same id (message_uni, message_mail_uni, cyphering_on): one style.
# mat_*: Google Material Symbols (Apache-2.0, Outlined, wght 500 = a stem as heavy as Tabler's stroke at 15 px) where Tabler is weak.
# Ours, in core os/data/icons/status: the three blank animation frames and the secured-WLAN glyph (no Tabler equivalent).
# Shared glyphs: the Bluetooth visible/hidden pairs, vm0/1/2/12, usb_memc_*, divert*.
STAT_ALIASES = {
    "qgn_stat_bt_uni": "mat_bluetooth_connected", "qgn_stat_bt_invisible_uni": "mat_bluetooth_connected",
    "qgn_stat_mod_bt": "mat_bluetooth_searching", "qgn_stat_mod_bt_invisible_uni": "mat_bluetooth",   # visible = discoverable
    "qgn_stat_wlan_active_uni": "wifi", "qgn_stat_wlan_active": "wifi",
    "qgn_stat_wlan_avail_uni": "wifi-1", "qgn_stat_wlan_avail": "wifi-1",
    "qgn_stat_message_uni": "mail", "qgn_stat_message_data_uni": "mail", "qgn_stat_message_other_uni": "mail",
    "qgn_stat_message_mail_uni": "at", "qgn_stat_message_remote_uni": "mailbox", "qgn_stat_message_fax_uni": "printer",
    "qgn_stat_missed_calls_uni": "mat_phone_missed", "qgn_stat_poc_missed_uni": "mat_phone_missed",
    "qgn_stat_outbox_uni": "send",
    "qgn_stat_im_uni": "message-circle", "qgn_stat_joint_im_uni": "messages",
    "qgn_stat_vm0_uni": "mat_voicemail", "qgn_stat_vm1_uni": "mat_voicemail",
    "qgn_stat_vm2_uni": "mat_voicemail", "qgn_stat_vm12_uni": "mat_voicemail",
    "qgn_stat_cale_uni": "calendar-exclamation", "qgn_stat_alarm": "alarm", "qgn_stat_clk_stp_watch_uni": "stopwatch",
    "qgn_stat_cyphering_on": "shield-lock", "qgn_stat_cyphering_on_uni": "shield-lock", "qgn_stat_keyguard": "lock",
    "qgn_stat_loc_gps_uni": "gps", "qgn_stat_loc": "map-pin", "qgn_stat_loc_on": "map-pin", "qgn_stat_loc_off": "map-pin-off",
    "qgn_stat_memc_uni": "device-sd-card",
    "qgn_stat_usb_uni": "usb", "qgn_stat_usb_memc_connect_uni": "usb", "qgn_stat_usb_memc_transfer_uni": "usb",
    "qgn_stat_ihf": "volume-2",
    "qgn_stat_divert0": "phone-outgoing", "qgn_stat_divert1": "phone-outgoing", "qgn_stat_divert12": "phone-outgoing",
    "qgn_stat_divert2": "phone-outgoing", "qgn_stat_divert_vm": "phone-outgoing",
    "qgn_stat_line2": "number-2", "qgn_stat_video_sharing": "video", "qgn_stat_zone_home": "home",
    "qgn_stat_carkit": "car", "qgn_stat_headset": "headphones", "qgn_stat_headset_unavailable": "headphones-off",
    "qgn_stat_tvout": "device-tv", "qgn_stat_indi_mtv_on": "device-tv-old", "qgn_stat_indi_mtv_rec": "player-record",
    "qgn_stat_hdmi_connect": "plug-connected", "qgn_stat_tty": "keyboard",
    "qgn_stat_poc_on": "microphone", "qgn_stat_poc_dnd": "microphone-off",
    "qgn_stat_tarm": "mat_memory", "qgn_stat_mod_tarm": "mat_memory",
    "qgn_stat_hac": "ear", "qgn_stat_loopset": "ear-scan",
    "qgn_stat_cdma_roaming_uni": "world", "qgn_stat_sync_uni": "refresh", "qgn_stat_servtab_uni": "mat_tab",
    "qgn_stat_fmtx_on_uni": "broadcast", "qgn_stat_fmtx_off_uni": "broadcast-off",
    "qgn_stat_ir_uni": "mat_infrared", "qgn_stat_voip_readiness": "phone-calling",
    "qgn_stat_wlan_active_secure": "qgn_stat_wlan_active_secure_uni",
}
ART_ALIASES.update(STAT_ALIASES)


# The Carbide.ui theme-model templates draw frame slices with 1-px guide strokes (#006400 normal, #00386D
# pressed) so a designer sees how a 9-slice frame is cut; on screen they showed as "wireframe" boxes inside every
# softkey and control button. Staged without them, the slices are plain fills.
_GUIDE = re.compile(r'\s*<(?:rect|polygon)\b[^>]*fill="#(?:006400|00386D)"[^>]*/>', re.I)


# Tabler Icons draw in `currentColor` (a CSS keyword SVG-Tiny / the NVG encoder does not know) with the stroke set on the root;
# the status indicators are monochrome masks, so black. STAT_STROKE: Tabler's 2 on the 24 grid is 1.25 px in the 15 px indicator
# cell; the status glyphs use a heavier line so they stay readable there (core os/data/icons/status/README.md).
STAT_STROKE = "2.6"
# The 24 grid has 2 units of padding a side (stroke included); the indicator cell is 15 px tall, so the art is cropped to the
# live area and drawn into a STAT_BOX-unit square (15 px / 21 = 0.71 px per unit instead of 0.63): bigger glyphs, a 1.9 px line.
# The crop is done by moving the geometry (the NVG viewBox origin stays 0,0).
STAT_CROP = 1.5
STAT_BOX = 21


def _tabler_style(dst: str, stem: str) -> None:
    with open(dst, encoding="utf-8", errors="surrogateescape") as fh:
        svg = fh.read()
    if 'viewBox="0 -960 960 960"' in svg and stem.startswith("qgn_stat_"):
        # Material Symbols (Outlined, weight 500, 24 px): FILLED outlines on a 960 grid with a negative origin. Same live-area crop
        # as the stroked Tabler art (1.5 of 24 units a side), drawn into STAT_BOX units; no stroke to set.
        k = STAT_BOX / (960.0 - 2 * STAT_CROP * 40) * (960.0 / 960.0)
        svg = svgnorm.normalize(svg, (-STAT_CROP * 40 * k, (960 - STAT_CROP * 40) * k), k)
        svg = re.sub(r"<svg[^>]*>", '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">'
                     % ((STAT_BOX,) * 4), svg, count=1)
    elif "currentColor" in svg:
        svg = svg.replace("currentColor", "#000000")
        if stem.startswith("qgn_stat_"):
            svg = svgnorm.normalize(svg, (-STAT_CROP, -STAT_CROP))   # the NVG encoder drops a path with an arc: Tabler's rounded corners are all arcs
            svg = re.sub(r'stroke-width="2"', 'stroke-width="%s"' % STAT_STROKE, svg, count=1)
            svg = re.sub(r'width="24"\s+height="24"\s+viewBox="0 0 24 24"',
                         'width="%d" height="%d" viewBox="0 0 %d %d"' % ((STAT_BOX,) * 4), svg, count=1)
    else:
        return
    with open(dst, "w", encoding="utf-8", errors="surrogateescape", newline="") as fh:
        fh.write(svg)


def copy_art(src: str, dst: str, stem: str) -> bool:
    """Stage one artwork SVG; frame slices (qgn_fr_*) lose the template's guide strokes. -> stripped?"""
    shutil.copyfile(src, dst)
    if not stem.startswith("qgn_fr_"):
        _tabler_style(dst, stem)
        return False
    with open(dst, encoding="utf-8", errors="surrogateescape") as fh:
        svg = fh.read()
    clean, n = _GUIDE.subn("", svg)
    if n:
        with open(dst, "w", encoding="utf-8", errors="surrogateescape", newline="") as fh:
            fh.write(clean)
    return bool(n)


def switch(s: str) -> str:
    """a bld.inf depth switch (/c16,8) as mifconv on Linux takes it (-c16,8)"""
    return "-" + s[1:] if s.startswith("/") else s


def build(target: str, tokens: list[str], comp_dir: str) -> bool:
    target = os.path.splitext(target)[0] + ".mif"     # a TARGETFILE x.mbm (mce_aif) still gives x.mif
    # staged (and mifconv run) in a local temp folder: the 32-bit mifconv cannot open files on a bind mount with
    # 64-bit inodes, which BUILD usually is
    tmp = tempfile.mkdtemp(prefix="mif-")
    stage = os.path.join(tmp, "src")
    os.makedirs(stage)
    idx = art_index([os.path.dirname(comp_dir)])
    params, real, fake, depth = [], 0, 0, "/c8,8"
    for t in tokens:
        t = t.rstrip("\\")              # list files continue lines with a backslash (browser: qgn_x.bmp\)
        if not t:
            continue
        if MBG.DEPTH.match(t):
            # a 1-bit mask (podcatcher: -c16,1 *.svg) has no meaning for vector art, which carries its own alpha: mifconv
            # refuses it; every other list uses a ",8" mask
            depth = re.sub(r"c\d+,1$", "c8,8", t, flags=re.I) if VECTOR else t
            continue
        if t.startswith(("-", "/")) and not re.search(r"\.(svg|bmp)$", t, re.I):
            continue
        stem = re.split(r"[\\/]", t)[-1].rsplit(".", 1)[0].lower()
        if not VECTOR:
            # OUR bitmap placeholder: black mask = fully transparent; cursors = a visible bar
            cursor = "cursor" in stem
            with open(os.path.join(stage, stem + ".bmp"), "wb") as fh:
                fh.write(bmp24(2, 20, (255, 255, 255)) if cursor else bmp24(8, 8, (128, 128, 128)))
            if "," in depth:
                suffix = "_mask_soft" if depth.endswith(",8") else "_mask"
                with open(os.path.join(stage, stem + suffix + ".bmp"), "wb") as fh:
                    fh.write(bmp24(2, 20, (255, 255, 255)) if cursor else bmp24(8, 8, (0, 0, 0)))
            fake += 1
            params.append(f"{switch(depth)} {stem}.bmp")
            continue
        dst = os.path.join(stage, stem + ".svg")
        if stem in idx:
            copy_art(idx[stem], dst, stem)
            real += 1
        else:
            with open(dst, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(PLACEHOLDER)
            fake += 1
        params.append(f"{switch(depth)} {stem}.svg")
    pfile = os.path.join(stage, "_params.txt")
    with open(pfile, "w", newline="\n") as fh:
        fh.write("\n".join(params) + "\n")
    for stale in (os.path.join(OUT, target), os.path.join(OUT, os.path.splitext(target)[0] + ".mbm")):
        if os.path.isfile(stale):
            os.remove(stale)
    mif = os.path.join(tmp, target)
    # /I /T relative (cwd = stage): with absolute ones, long icon names (peninputgenericvkb's 53-char
    # qgn_indi_fep_button_case_numeric_arabic_indic_sel) overflowed the SVG encoder's temp paths
    # ("Error deleting file (svg conversion)")
    shutil.copy(PALETTE, os.path.join(tmp, "palette.pal"))
    r = subprocess.run([MIFCONV, mif, "-E", "-I.", "-T.", "-S" + os.path.dirname(SVGTENC),
                        "-P" + os.path.join(tmp, "palette.pal"), "-F" + pfile],
                       cwd=stage, capture_output=True, text=True, errors="replace")
    ok = r.returncode == 0 and os.path.isfile(mif)
    if not ok and VECTOR:
        # one SVG the encoder cannot take (podcatcher's Illustrator exports) stops the whole file, and with it every icon id the
        # app names: find the ones that fail alone, give those OUR placeholder, and run the list again
        bad = []
        for pl in params:
            parts = pl.split()
            if len(parts) != 2 or not parts[1].endswith(".svg"):
                continue
            one = os.path.join(tmp, "one.mif")
            if os.path.isfile(one):
                os.remove(one)
            r1 = subprocess.run([MIFCONV, one, "-E", "-I.", "-T.", "-S" + os.path.dirname(SVGTENC),
                                 "-P" + os.path.join(tmp, "palette.pal")] + parts,
                                cwd=stage, capture_output=True, text=True, errors="replace")
            if r1.returncode != 0 or not os.path.isfile(one):
                bad.append(parts[1])
        if bad:
            for b in bad:
                with open(os.path.join(stage, b), "w", encoding="utf-8", newline=None) as fh:
                    fh.write(PLACEHOLDER)
            real -= len(bad)
            fake += len(bad)
            print(f"  ! {target}: {len(bad)} SVG(s) the encoder rejects, placeholders: {' '.join(bad)}")
            r = subprocess.run([MIFCONV, mif, "-E", "-I.", "-T.", "-S" + os.path.dirname(SVGTENC),
                                "-P" + os.path.join(tmp, "palette.pal"), "-F" + pfile],
                               cwd=stage, capture_output=True, text=True, errors="replace")
            ok = r.returncode == 0 and os.path.isfile(mif)
    size = os.path.getsize(mif) if ok else 0
    if ok:
        for ext in (".mif", ".mbm"):
            f = os.path.splitext(mif)[0] + ext
            if os.path.isfile(f):
                shutil.copy(f, OUT)
    if os.environ.get("MIF_KEEP"):        # keep the staged inputs (what mifconv got), for comparing encoders
        shutil.copytree(stage, os.path.join(os.environ["MIF_KEEP"], os.path.splitext(target)[0]), dirs_exist_ok=True)
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"  {target}: {real} real + {fake} placeholder icons -> {size} B" if ok else
          f"  ! {target}: mifconv failed: {(r.stdout + r.stderr).strip()[-400:]}")
    return ok


def run(dirs: list[str]) -> int:
    if not shutil.which(MIFCONV):
        print("mifconv not found on PATH (the toolchain image carries it)")
        return 1
    os.makedirs(OUT, exist_ok=True)
    bad = 0
    for d in dirs:
        inf = [f for f in os.listdir(d) if f.lower() == "bld.inf"]
        if not inf:
            print(f"  ! no bld.inf in {d}")
            bad += 1
            continue
        text = MBG.inf_text(os.path.join(d, inf[0]))
        seen = set()   # output stems: mifconv writes <stem>.mif AND <stem>.mbm, whichever the target names
        # icon MAKEFILES in the same dir (the older S60 form, pushmtm/Group/PushMtmIcons.mk). Only the ones the
        # bld.inf runs (an active `gnumakefile` line) come before its mifconv blocks: many dirs keep a stale .mk
        # for the same target with the old list commented out of the bld.inf (calcsoft: icons_calcsoft.mk, 39
        # icons, vs the block's 60). Built first, it shifted every id the .mbg (from the block) names.
        mks = sorted(f for f in os.listdir(d) if f.lower().endswith(".mk"))
        used = mk_referenced(text)
        for mk in [m for m in mks if m.lower() in used]:
            for mif, _hdr, toks in MBG.mk_mifconv(os.path.join(d, mk)):
                if _stem(mif) not in seen:
                    seen.add(_stem(mif))
                    bad += 0 if build(mif.lower(), toks, d) else 1
        for blk in MBG.BLOCK.findall(text):
            opts = MBG.block_options(blk)
            target = opts.get("TARGETFILE", "").strip().lower()
            if not target or _stem(target) in seen:
                continue
            seen.add(_stem(target))
            if "SOURCEFILE" in opts:
                # relative to the bld.inf's dir, any case (mmsui: ../data/MmsUi_IconList.txt)
                src = _isfile_nocase(os.path.join(d, opts["SOURCEFILE"].strip().replace("\\", "/")))
                if not src:
                    print(f"  ! {target}: list {opts['SOURCEFILE']} missing")
                    bad += 1
                    continue
                toks = open(src, errors="replace").read().split()
            else:
                toks = opts.get("SOURCES", "").split()
            bad += 0 if build(target, toks, d) else 1
        # an unreferenced .mk still builds a target nothing else makes (the icon files shipped so far)
        for mk in [m for m in mks if m.lower() not in used]:
            for mif, _hdr, toks in MBG.mk_mifconv(os.path.join(d, mk)):
                if _stem(mif) not in seen:
                    seen.add(_stem(mif))
                    bad += 0 if build(mif.lower(), toks, d) else 1
    return 1 if bad else 0


def _stem(target: str) -> str:
    """logs.mbm and logs.mif are one output (logsui: an unreferenced bitmap makefile overwrote the block's logs.mif)."""
    return os.path.splitext(os.path.basename(target.replace("\\", "/")))[0].lower()


def mk_referenced(inf: str) -> set[str]:
    """The makefiles a bld.inf runs: `gnumakefile <x>.mk` lines outside comments, lower-case basenames."""
    text = re.sub(r"/\*.*?\*/", " ", inf, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return {re.split(r"[\\/]", m)[-1].lower()
            for m in re.findall(r"^\s*gnumakefile\s+(\S+)", text, re.I | re.M)}


def mmp_bitmaps(mmp: str) -> int:
    """An mmp's `START BITMAP <x>.mbm ... END` blocks (bmconv, not mifconv): SOURCE <depth> <bmp>...
    lines under SOURCEPATHs relative to the mmp. mifconv packs .bmp sources into an .mbm with the
    same one-entry-per-file order bmconv uses (the mask is its own entry: tools/mbg.py's header)."""
    text = open(mmp, errors="replace").read()
    bad = 0
    for mbm, blk in MBG.BITMAP.findall(text):
        if not re.match(r"^[\w.-]+$", mbm):
            continue
        spath, args = os.path.dirname(mmp), []
        tmp = tempfile.mkdtemp(prefix="mbm-")       # local copies: the 32-bit mifconv cannot read bind mounts
        for line in blk.splitlines():
            m = re.match(r"\s*SOURCEPATH\s+(\S+)", line, re.I)
            if m:
                spath = os.path.normpath(os.path.join(os.path.dirname(mmp), m.group(1).replace("\\", "/")))
                continue
            m = re.match(r"\s*SOURCE\s+(\S+)\s+(.*)", line, re.I)
            if m:
                for f in m.group(2).split():
                    src = _isfile_nocase(os.path.join(spath, f.replace("\\", "/")))
                    if not src:
                        print(f"  ! {mbm}: {f} missing")
                        bad += 1
                        continue
                    local = f"{len(args) // 2:03d}_" + os.path.basename(src)
                    shutil.copy(src, os.path.join(tmp, local))
                    args += ["-" + m.group(1).lower(), local]
        if not args:
            shutil.rmtree(tmp, ignore_errors=True)
            continue
        shutil.copy(PALETTE, os.path.join(tmp, "palette.pal"))
        r = subprocess.run([MIFCONV, mbm.lower(), "-Ppalette.pal", *args],
                           cwd=tmp, capture_output=True, text=True)
        out = os.path.join(tmp, mbm.lower())
        ok = r.returncode == 0 and os.path.isfile(out)
        if ok:
            shutil.copy(out, OUT)       # (mifconv's empty .mif index beside it is left behind)
        shutil.rmtree(tmp, ignore_errors=True)
        bad += 0 if ok else 1
        print(f"  {mbm.lower()}: {len(args) // 2} bitmaps" + ("" if ok else " FAILED " + r.stdout[-200:]))
    return bad


if __name__ == "__main__":
    args = sys.argv[1:]
    VECTOR = "--bitmap" not in args
    args = [a for a in args if a not in ("--vector", "--bitmap")]
    # @list: dirs one per line (registry-style paths, see paths.resolve; # comments), e.g. @$PHOREPOC_CORE/registry/mif_dirs.txt
    expanded = []
    for a in args:
        if a.startswith("@"):
            lst = a[1:] if os.path.isabs(a[1:]) else os.path.join(os.path.dirname(HERE), a[1:])
            for line in open(lst, encoding="utf-8"):
                line = line.split("#", 1)[0].strip()
                if line:
                    expanded.append(resolve(line))
        else:
            expanded.append(a)
    # an .mmp argument (or @list line) = its START BITMAP targets (mmp_bitmaps), a dir = its bld.inf
    mmps = [a for a in expanded if a.lower().endswith(".mmp")]
    args = [a for a in expanded if a not in mmps]
    os.makedirs(OUT, exist_ok=True)
    bad = sum(mmp_bitmaps(m) for m in mmps)
    rc = run(args or DEFAULT_DIRS) if args or not mmps else 0
    sys.exit(1 if bad or rc else 0)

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
    os.path.join(OS_ROOT, "data", "icons", "system"),   # OUR start-up / shutdown picture
    os.path.join(OS_ROOT, "data", "icons", "status"),
    os.path.join(OS_ROOT, "data", "icons", "status", "tabler"),   # Tabler Icons (MIT), only the files the status indicators use
    os.path.join(OS_ROOT, "data", "icons", "app", "tabler"),   # Tabler Icons (MIT), the glyphs of APP_ / LINE_ALIASES the status set lacks
    os.path.join(OS_ROOT, "data", "icons", "status", "material"),   # Material Symbols (Apache-2.0), Outlined weight 500, mat_<name>.svg
    os.path.join(BASE, "oss.FCL.sftools.dev.ui", "carbideui", "Symbian3", "config", "model"),
    os.path.join(BASE, "oss.FCL.sftools.dev.ui", "carbideui", "com.nokia.tools.theme.s60.50",
                 "config", "model"),
    os.path.join(BASE, "../symbian-rcl3/oss.FCL.sf.mw.uiresources", "skins", "AknSkinContent", "srcdata", "haze"),
    os.path.join(BASE, "../symbian-rcl3/oss.FCL.sf.mw.uiresources", "skins", "AknSkinContent", "srcdata", "jing"),
    # pictures the release carries in the folder of ONE program while others ask for them too (last: they only fill gaps)
    os.path.join(BASE, "oss.FCL.sf.mw.classicui", "uifw", "AvKon", "smileyicons"),   # the smileys of messages
    os.path.join(BASE, "oss.FCL.sf.app.photos", "data", "Wait"),   # the wait ring: Photos, the video player, messages, the radio
    os.path.join(BASE, "../symbian-rcl3/oss.FCL.sf.mw.inputmethods", "textinput", "peninputgenericitut", "srcdata", "graphics"),
    os.path.join(BASE, "../symbian-rcl3/oss.FCL.sf.app.webuis", "browserui", "browser", "data"),   # leave full screen
    os.path.join(BASE, "../symbian-rcl3/oss.FCL.sf.app.homescreen", "menufw", "menusuites", "foldersuite", "gfx"),   # move arrows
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


TEXT_ROWS = 84      # QsnTextColors up to #84 (AknsConstants.h): #80 = button text, #82 / #83 = answer / reject, #84 = a pressed button's text


def add_text_rows(text: str) -> str:
    """A skin descriptor whose QsnTextColors table stops before the button texts -> the missing rows in the theme's own softkey
    text colour (#13), which is made for the same surface. The 2010 themes carry 73 rows; a CAknButton found no row 80 and kept the toolkit's dark default, which was
    hardly readable on a dark theme (Clock's "New Alarm"). #85, the calendar's underlined today, is left to the application."""
    def pad(m):
        rows = re.findall(r"RGB=(0x[0-9a-fA-F]+)", m.group(2))
        if len(rows) < 13 or len(rows) >= TEXT_ROWS:
            return m.group(0)
        nl = "\r\n" if "\r\n" in m.group(0) else "\n"
        return m.group(1) + m.group(2) + ("\tRGB=" + rows[12] + nl) * (TEXT_ROWS - len(rows)) + m.group(3)
    return re.sub(r"(COLORTABLE[ \t]+IID=QsnTextColors[^\n]*\n)((?:[ \t]*(?:RGB=0x[0-9a-fA-F]+|//)[^\n]*\n|[ \t]*\r?\n)+)([ \t]*END)",
                  pad, text)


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


# the parts of an icon id that name its SIZE or the PLACE it is shown in, not what it shows. No state words (_on, _off, _inactive):
# the icon of another state would say something wrong.
_SIZE = re.compile(r"_(?:large|medium|small|super|sub|add|cxt|lst|tab\d?)$")
_SIZES = ("", "_large", "_medium", "_small", "_sub", "_super", "_add", "_tab2", "_tab3", "_tab4")


def art_for(stem: str, idx: dict[str, str]) -> str | None:
    """The artwork of an icon id: its own, else the release's art of the same icon in another size (qgn_prop_mmc_memc ->
    qgn_prop_mmc_memc_large). Vector art fits every size; the release carries many icons in one size only."""
    if stem in idx:
        return idx[stem]
    base = _SIZE.sub("", stem)
    return next((idx[base + z] for z in _SIZES if base + z in idx), None) if base.startswith("qgn_") else None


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

# Icons applications draw in the SKIN'S colour (tab groups: akntabgrp.cpp paints the icon's shape in the active / passive tab
# colour; AknsUtils::CreateColorIconL): only the shape of the artwork counts, so black line art fits every skin. The release has no
# artwork for these ids and the tabs were empty. Only ids without artwork of their own are filled. Icons drawn in their own colours
# do not belong here: black lines vanish on a dark skin.
APP_ALIASES = {
    # Clock
    "qgn_prop_clk_clock_tab4": "clock", "qgn_prop_clk_wrld_clk_tab4": "world", "qgn_indi_alarm_inactive_add": "alarm-off",
    # Contacts
    "qgn_prop_contact_detail_tab2": "id", "qgn_prop_group_open_tab1": "users", "qgn_prop_group_tab3": "users",
    "qgn_prop_list_tab3": "list", "qgn_prop_pb_contacts_tab1": "address-book", "qgn_prop_pb_contacts_tab3": "address-book",
    "qgn_prop_pb_personal_tab4": "user", "qgn_prop_pb_photo_tab3": "photo",
    # Logs
    "qgn_prop_log_calls_in_tab3": "phone-incoming", "qgn_prop_log_calls_missed_tab3": "phone-x",
    "qgn_prop_log_calls_out_tab3": "phone-outgoing", "qgn_prop_log_calls_tab3": "phone", "qgn_prop_log_counters_tab2": "chart-bar",
    "qgn_prop_log_gprs_tab3": "arrows-up-down", "qgn_prop_log_logs_tab2": "history", "qgn_prop_log_timers_tab3": "clock-hour-4",
    # Messaging
    "qgn_prop_mce_dr_tab4": "file-check", "qgn_prop_mce_outbox_tab4": "mailbox", "qgn_prop_mce_sent_tab4": "send",
    "qgn_prop_mce_remote_tab4": "server", "qgn_prop_mce_remote_on_tab4": "server",
    # Bluetooth
    "qgn_prop_bt_devices_tab3": "bluetooth", "qgn_prop_bt_blocked_tab3": "ban", "qgn_prop_bt_set_tab3": "settings",
    # File Manager
    "qgn_prop_folder_tab": "folder", "qgn_prop_fmgr_remote_drive_tab": "server",
    # Settings
    "qgn_prop_set_device_tab4": "device-mobile", "qgn_prop_set_network_tab4": "antenna-bars-5",
    "qgn_prop_cams_set_image_tab2": "photo", "qgn_prop_cams_set_video_tab2": "video",
    # the kind of mobile data connection beside the signal bars (the antenna's place while the phone is attached)
    "qgn_indi_signal_gprs_attach": "signal-g", "qgn_indi_signal_gprs_context": "signal-g",
    "qgn_indi_signal_gprs_multipdp": "signal-g", "qgn_indi_signal_gprs_suspended": "signal-g",
    "qgn_indi_signal_pd_attach": "signal-g", "qgn_indi_signal_pd_context": "signal-g", "qgn_indi_signal_pd_multipdp": "signal-g",
    "qgn_indi_signal_pd_suspended": "signal-g", "qgn_indi_signal_egprs_icon": "signal-e",
    "qgn_indi_signal_egprs_attach": "signal-e", "qgn_indi_signal_egprs_context": "signal-e",
    "qgn_indi_signal_egprs_multipdp": "signal-e", "qgn_indi_signal_egprs_suspended": "signal-e",
    "qgn_indi_signal_wcdma_icon": "signal-3g", "qgn_indi_signal_wcdma_attach": "signal-3g",
    "qgn_indi_signal_wcdma_context": "signal-3g", "qgn_indi_signal_wcdma_multipdp": "signal-3g",
    "qgn_indi_signal_wcdma_suspended": "signal-3g", "qgn_indi_signal_hsdpa_icon": "signal-h",
    "qgn_indi_signal_hsdpa_attach": "signal-h", "qgn_indi_signal_hsdpa_context": "signal-h",
    "qgn_indi_signal_hsdpa_multipdp": "signal-h", "qgn_indi_signal_hsdpa_suspended": "signal-h",
    "qgn_indi_signal_no_service": "antenna-bars-off", "qgn_indi_signal_offline": "plane",
    # the message editor
    "qgn_prop_folder_message_tab1": "mail", "qgn_prop_folder_sms_tab1": "mail", "qgn_prop_folder_message_attach_tab1": "paperclip",
    "qgn_indi_msg_list_tab1": "list",
}
ART_ALIASES.update(APP_ALIASES)

# Icons drawn in their own colours that have no artwork -> the release's own picture of the same thing (its other applications
# carry one): the look stays the platform's, and black line art would vanish on a dark skin. A state keeps its meaning (unread =
# the closed envelope, read = the open one, held = the resting receiver); an id the release has no fitting picture for stays empty.
RELEASE_ALIASES = {
    # Videos
    "qgn_prop_recent_thumbnail_video": "qgn_prop_album_video", "qgn_prop_captured_thumbnail_video": "qgn_prop_file_video",
    "qgn_prop_download_thumbnail_video": "qgn_prop_download_video", "qgn_prop_ovi_thumbnail_video": "qgn_prop_download_video",
    "qgn_prop_service_thumbnail_video": "qgn_prop_folder_video", "qgn_prop_mtv_prog_clip": "qgn_prop_file_video",
    # files by type (File Manager, the file and media pickers)
    "qgn_prop_fmgr_file_image": "qgn_prop_file_images_sub", "qgn_prop_fmgr_file_video": "qgn_prop_file_video",
    "qgn_prop_fmgr_file_sound": "qgn_prop_file_audio", "qgn_prop_fmgr_file_voicerec": "qgn_prop_file_sounds",
    "qgn_prop_fmgr_file_playlist": "qgn_prop_file_playlist", "qgn_prop_fmgr_file_link": "qgn_prop_file_links_sub",
    "qgn_prop_fmgr_file_other": "qgn_prop_file_all_sub", "qgn_indi_usb_memc": "qgn_prop_usb_memc_large",
    # Contacts and Logs: number types, places
    "qgn_prop_nrtyp_call": "qgn_prop_pb_comm_call", "qgn_prop_nrtyp_phone": "qgn_prop_pb_comm_call",
    "qgn_prop_nrtyp_mobile": "qgn_prop_bt_phone", "qgn_prop_nrtyp_video": "qgn_prop_pb_comm_vcall",
    "qgn_prop_nrtyp_vcall": "qgn_prop_pb_comm_vcall", "qgn_prop_nrtyp_voip": "qgn_prop_pb_comm_voip",
    "qgn_prop_nrtyp_sip": "qgn_prop_pb_comm_voip", "qgn_prop_nrtyp_email": "qgn_prop_pb_comm_email",
    "qgn_prop_nrtyp_chat": "qgn_prop_pb_comm_chat", "qgn_prop_nrtyp_url": "qgn_prop_pb_comm_url",
    "qgn_prop_nrtyp_address": "qgn_prop_pb_comm_valid_lm", "qgn_prop_nrtyp_tone": "qgn_prop_file_audio",
    "qgn_prop_nrtyp_fax": "qgn_menu_fax", "qgn_prop_nrtyp_note": "qgn_prop_pinb_link_note_id",
    "qgn_prop_locev_map": "qgn_prop_pb_comm_valid_lm", "qgn_prop_pb_no_valid_lm": "qgn_prop_pb_comm_no_valid_lm",
    "qgn_prop_cmail_action_call": "qgn_prop_pb_comm_call", "qgn_prop_cmail_action_call_video": "qgn_prop_pb_comm_vcall",
    "qgn_prop_cmail_action_voip": "qgn_prop_pb_comm_voip", "qgn_prop_cmail_action_msg": "qgn_prop_pb_comm_message",
    "qgn_prop_cmail_action_email": "qgn_prop_pb_comm_email", "qgn_prop_cmail_action_audio": "qgn_prop_file_sounds",
    # Messaging
    "qgn_prop_mce_sms_unread": "qgn_prop_mce_sms_title", "qgn_prop_mce_sms_unread_urgent": "qgn_prop_mce_sms_title",
    "qgn_prop_mce_sms_read_urgent": "qgn_prop_mce_sms_read", "qgn_prop_mce_mms_unread": "qgn_prop_mce_sms_title",
    "qgn_prop_mce_mms_read": "qgn_prop_mce_sms_read", "qgn_prop_mce_mail_fet_unread": "qgn_prop_mce_sms_title",
    "qgn_prop_mce_mail_fet_read": "qgn_prop_mce_sms_read", "qgn_prop_mce_push_unread": "qgn_prop_mce_sms_title",
    "qgn_prop_mce_push_read": "qgn_prop_mce_sms_read", "qgn_prop_mce_notif_unread": "qgn_prop_mce_sms_title",
    "qgn_prop_mce_notif_read": "qgn_prop_mce_sms_read", "qgn_prop_mce_bt_unread": "qgn_prop_mce_bt_read",
    "qgn_prop_mce_audio": "qgn_prop_file_sounds", "qgn_prop_mce_audio_unread": "qgn_prop_file_sounds",
    "qgn_prop_mce_postcard": "qgn_menu_mce_postcard", "qgn_prop_wml_sms": "qgn_prop_mce_sms_title",
    # connections
    "qgn_prop_wlan_bearer": "qgn_prop_cmon_wlan_avail", "qgn_prop_set_conn_bearer_avail_wlan": "qgn_prop_cmon_wlan_avail",
    "qgn_prop_cmon_wlan_conn": "qgn_prop_cmon_conn_active", "qgn_prop_wml_gprs": "qgn_prop_cmon_conn_active",
    "qgn_prop_set_conn_bearer_avail_packetdata": "qgn_prop_cmon_conn_active",
    "qgn_prop_set_conn_dest_internet": "qgn_prop_file_download", "qgn_prop_set_conn_dest_internet_small": "qgn_prop_file_download",
    "qgn_prop_set_conn_dest_wap": "qgn_prop_file_download", "qgn_prop_set_conn_dest_wap_small": "qgn_prop_file_download",
    "qgn_prop_set_conn_dest_mms": "qgn_prop_mce_sms_title", "qgn_prop_set_conn_dest_mms_small": "qgn_prop_mce_sms_title",
    # Recorder, Music, the video player: the buttons
    "qgn_indi_vorec_button_play": "qgn_indi_mup4_play", "qgn_indi_vorec_button_pause": "qgn_indi_mup4_pause",
    "qgn_indi_vorec_button_pause_inactive": "qgn_indi_mup4_pause_dimmed", "qgn_indi_vorec_button_stop": "qgn_indi_mup4_stop",
    "qgn_indi_vorec_button_stop_inactive": "qgn_indi_mup4_stop_dimmed", "qgn_indi_vorec_button_forw": "qgn_indi_mup4_forward",
    "qgn_indi_vorec_button_forw_inactive": "qgn_indi_mup4_forward_dimmed", "qgn_indi_vorec_button_rew": "qgn_indi_mup4_rewind",
    "qgn_indi_vorec_button_rew_inactive": "qgn_indi_mup4_rewind_dimmed", "qgn_indi_vorec_button_rec": "qgn_indi_cam4_tb_record",
    "qgn_indi_vorec_button_play_inactive": "qgn_prop_image_tb_play2_dimmed", "qgn_graf_mup_npv_icon_play": "qgn_indi_mup_play",
    "qgn_graf_mup_npv_icon_pause": "qgn_indi_mup_pause", "qgn_graf_mup_npv_icon_repeat": "qgn_indi_mup_repeat",
    "qgn_graf_mup_npv_icon_shuffle": "qgn_indi_mup_random", "qgn_graf_mup_status_pop_play": "qgn_indi_mup4_play",
    "qgn_graf_mup_status_pop_pause": "qgn_indi_mup4_pause", "qgn_prop_fusionplayer_tb_next": "qgn_indi_mup4_forward",
    "qgn_prop_fusionplayer_tb_next_dimmed": "qgn_indi_mup4_forward_dimmed",
    "qgn_prop_fusionplayer_tb_next_focused": "qgn_indi_mup4_forward_focused", "qgn_prop_fusionplayer_tb_prev": "qgn_indi_mup4_rewind",
    "qgn_prop_fusionplayer_tb_prev_dimmed": "qgn_indi_mup4_rewind_dimmed",
    "qgn_prop_fusionplayer_tb_prev_focused": "qgn_indi_mup4_rewind_focused",
    "qgn_indi_onimage_audio": "qgn_prop_file_audio", "qgn_indi_mp_ongoing_interrupt": "qgn_indi_mup4_pause",
    "qgn_indi_mms_play": "qgn_indi_mup4_play", "qgn_indi_mms_pause": "qgn_indi_mup4_pause", "qgn_graf_mms_play": "qgn_indi_mup4_play",
    # moving an icon in the menu
    "qgn_indi_org_arrow_up": "qgn_move_arrow_top", "qgn_indi_org_arrow_down": "qgn_move_arrow_bottom",
    "qgn_indi_org_arrow_left": "qgn_move_arrow_left", "qgn_indi_org_arrow_right": "qgn_move_arrow_right",
    # the arrow keys of the touch keypad
    "qgn_indi_fep_arrow_up": "qgn_graf_scroll_arrow_up", "qgn_indi_fep_arrow_down": "qgn_graf_scroll_arrow_down",
    "qgn_indi_fep_arrow_left": "qgn_graf_scroll_arrow_left", "qgn_indi_fep_arrow_right": "qgn_graf_scroll_arrow_right",
    # calls: the same call state (conference, second line, no ciphering)
    "qgn_indi_call_active_2": "qgn_indi_call_active", "qgn_indi_call_active_conf": "qgn_indi_call_active",
    "qgn_indi_call_active_conf_cyph_off": "qgn_indi_call_active", "qgn_indi_call_active_cyph_off": "qgn_indi_call_active",
    "qgn_indi_call_active_cyph_off_2": "qgn_indi_call_active", "qgn_indi_call_active_emergency": "qgn_indi_call_active",
    "qgn_indi_call_disconn_conf": "qgn_indi_call_disconn", "qgn_indi_call_disconn_conf_cyph_off": "qgn_indi_call_disconn",
    "qgn_indi_call_disconn_cyph_off": "qgn_indi_call_disconn", "qgn_indi_call_held_conf": "qgn_indi_call_held",
    "qgn_indi_call_held_conf_cyph_off": "qgn_indi_call_held", "qgn_indi_call_held_cyph_off": "qgn_indi_call_held",
    "qgn_indi_call_waiting_cyph_off_1": "qgn_indi_call_waiting_1", "qgn_indi_call_waiting_cyph_off_2": "qgn_indi_call_waiting_2",
    "qgn_indi_call_voip_active": "qgn_indi_call_active", "qgn_indi_call_voip_active_2": "qgn_indi_call_active",
    "qgn_indi_call_voip_active_conf": "qgn_indi_call_active", "qgn_indi_call_voip_disconn": "qgn_indi_call_disconn",
    "qgn_indi_call_voip_disconn_conf": "qgn_indi_call_disconn", "qgn_indi_call_voip_held": "qgn_indi_call_held",
    "qgn_indi_call_voip_held_conf": "qgn_indi_call_held", "qgn_indi_call_voip_waiting_1": "qgn_indi_call_waiting_1",
    "qgn_indi_call_voip_waiting_2": "qgn_indi_call_waiting_2",
    # smileys: the still picture of an animated one
    "qgn_indi_smiley_coffee": "qgn_indi_smiley_anim_coffee", "qgn_indi_smiley_connive": "qgn_indi_smiley_anim_connive",
    "qgn_indi_smiley_denial": "qgn_indi_smiley_anim_denial", "qgn_indi_smiley_flirt": "qgn_indi_smiley_anim_flirt",
    "qgn_indi_smiley_frustrated": "qgn_indi_smiley_anim_frustrated", "qgn_indi_smiley_gum": "qgn_indi_smiley_anim_gum",
    "qgn_indi_smiley_idea": "qgn_indi_smiley_anim_idea", "qgn_indi_smiley_innocent": "qgn_indi_smiley_anim_innocent",
    "qgn_indi_smiley_laugh": "qgn_indi_smiley_anim_laugh", "qgn_indi_smiley_party": "qgn_indi_smiley_anim_party",
    "qgn_indi_smiley_run": "qgn_indi_smiley_anim_run", "qgn_indi_smiley_silly": "qgn_indi_smiley_anim_silly",
    "qgn_indi_smiley_sleep": "qgn_indi_smiley_anim_sleep", "qgn_indi_smiley_surprised": "qgn_indi_smiley_anim_surprised",
    # wait and progress bars, sliders (older names of the same parts)
    "qgn_graf_wait_bar_1": "qgn_graf_bar_wait_1", "qgn_graf_wait_bar_2": "qgn_graf_bar_wait_2",
    "qgn_graf_wait_bar_3": "qgn_graf_bar_wait_3", "qgn_graf_wait_bar_4": "qgn_graf_bar_wait_4",
    "qgn_graf_wait_bar_5": "qgn_graf_bar_wait_5", "qgn_graf_wait_bar_6": "qgn_graf_bar_wait_6",
    "qgn_graf_wait_bar_7": "qgn_graf_bar_wait_7", "qgn_graf_status_small_wait_01": "qgn_graf_bar_wait_1",
    "qgn_graf_status_small_wait_02": "qgn_graf_bar_wait_2", "qgn_graf_status_small_wait_03": "qgn_graf_bar_wait_3",
    "qgn_graf_status_small_wait_04": "qgn_graf_bar_wait_4", "qgn_graf_status_small_wait_05": "qgn_graf_bar_wait_5",
    "qgn_graf_status_small_wait_06": "qgn_graf_bar_wait_6", "qgn_graf_status_small_wait_07": "qgn_graf_bar_wait_7",
    "qgn_graf_progress_bar": "qgn_graf_bar_progress", "qgn_graf_status_small_prog": "qgn_graf_bar_progress",
    "qgn_graf_vorec_progress_bar": "qgn_graf_bar_progress", "qgn_graf_nslider_mup_end_bottom": "qgn_graf_nslider_vertical_bottom",
    "qgn_graf_nslider_mup_end_top": "qgn_graf_nslider_vertical_top",
    "qgn_graf_nslider_mup_marker": "qgn_graf_nslider_vertical_marker",
    "qgn_graf_nslider_mup_middle": "qgn_graf_nslider_vertical_middle",
    "qgn_graf_nslider_imed_end_left": "qgn_graf_nslider_end_left", "qgn_graf_nslider_imed_end_right": "qgn_graf_nslider_end_right",
    "qgn_graf_nslider_imed_marker": "qgn_graf_nslider_marker", "qgn_graf_nslider_imed_middle": "qgn_graf_nslider_middle",
    # sound, calls, messages, folders
    "qgn_indi_speaker_active": "qgn_indi_speaker", "qgn_indi_speaker_passive": "qgn_indi_speaker",
    "qgn_graf_call_first_one_active_emergency": "qgn_graf_call_first_one_active",
    "qgn_indi_call_voip_callsta_disconn": "qgn_indi_call_disconn", "qgn_indi_call_waiting_disconn": "qgn_indi_call_disconn",
    "qgn_indi_call_waiting_disconn_cyph_off": "qgn_indi_call_disconn", "qgn_indi_radio_playing": "qgn_indi_mup4_play",
    "qgn_indi_media_fullscreen_play": "qgn_indi_mup4_play", "qgn_indi_media_thumbnail": "qgn_indi_mup4_play", "qgn_graf_mms_audio_play": "qgn_indi_mup4_play",
    "qgn_prop_mce_mms_title": "qgn_prop_mce_sms_title", "qgn_prop_mce_email_title": "qgn_prop_mce_sms_title",
    "qgn_prop_mce_mail_unfet_unread": "qgn_prop_mce_sms_title", "qgn_prop_mce_smart_unread": "qgn_prop_mce_sms_title",
    "qgn_prop_mce_ir_unread": "qgn_prop_mce_sms_title", "qgn_prop_mce_mail_unfet_read": "qgn_prop_mce_sms_read",
    "qgn_prop_mce_smart_read": "qgn_prop_mce_sms_read", "qgn_prop_mce_ir_read": "qgn_prop_mce_sms_read",
    "qgn_prop_mce_unknown_read": "qgn_prop_mce_sms_read", "qgn_prop_folder_small_new": "qgn_prop_folder_small",
    "qgn_prop_folder_temp": "qgn_prop_folder_small", "qgn_prop_folder_apps_medium": "qgn_prop_folder_small",
    "qgn_prop_folder_current": "qgn_prop_folder_small", "qgn_prop_folder_sub_subs": "qgn_prop_folder_small",
    "qgn_prop_folder_sub_subs_new": "qgn_prop_folder_small", "qgn_prop_folder_sub_unsubs_new": "qgn_prop_folder_small",
    "qgn_prop_folder_subs": "qgn_prop_folder_small", "qgn_prop_folder_subs_new": "qgn_prop_folder_small",
    "qgn_prop_folder_unsubs_new": "qgn_prop_folder_small", "qgn_prop_hl_folder": "qgn_prop_folder_small",
    "qgn_prop_hl_folder_open": "qgn_prop_folder_small", "qgn_graf_mms_audio_inserted": "qgn_prop_file_audio",
    "qgn_graf_mms_image_corrupted": "qgn_prop_image_corrupted", "qgn_graf_mms_video_corrupted": "qgn_prop_video_corrupted",
    "qgn_graf_mms_object_corrupt": "qgn_prop_image_corrupted", "qgn_graf_mms_audio_corrupted": "qgn_graf_mup_lst_corrupttrack",
    "qgn_note_keyguard_locked_anim_1": "qgn_note_keyguard", "qgn_note_keyguard_locked_anim_2": "qgn_note_keyguard",
    "qgn_note_keyguard_locked_anim_3": "qgn_note_keyguard", "qgn_note_keyguard_locked_anim_4": "qgn_note_keyguard",
    "qgn_note_keyguard_tounlock_anim_1": "qgn_note_keyguard_2", "qgn_note_keyguard_tounlock_anim_2": "qgn_note_keyguard_2",
    "qgn_note_keyguard_tounlock_anim_3": "qgn_note_keyguard_2", "qgn_note_keyguard_tounlock_anim_4": "qgn_note_keyguard_2",
    "qgn_note_keyguard_unlocked_anim_1": "qgn_note_keyguard_2", "qgn_note_keyguard_unlocked_anim_2": "qgn_note_keyguard_2",
    "qgn_note_keyguard_unlocked_anim_3": "qgn_note_keyguard_2", "qgn_note_keyguard_unlocked_anim_4": "qgn_note_keyguard_2",
}
ART_ALIASES.update(RELEASE_ALIASES)

# Icons the release has no picture for at all: line art from core, in the light blue of the platform's own line icons (it reads on
# dark and light skins; where the skin paints the icon only its shape counts).
LINE_COLOUR = "#8CA9CF"
LINE_ALIASES = {
    # Bluetooth: kinds of device (connected or not: the list marks it)
    "qgn_prop_bt_audio": "headphones", "qgn_prop_bt_audio_connect": "headphones", "qgn_prop_bt_headset": "headset",
    "qgn_prop_bt_carkit": "car", "qgn_prop_bt_car_kit_connect": "car", "qgn_prop_bt_computer": "device-laptop",
    "qgn_prop_bt_computer_connect": "device-laptop", "qgn_prop_bt_keyboard": "keyboard", "qgn_prop_bt_keyboard_connect": "keyboard",
    "qgn_prop_bt_mouse": "mouse", "qgn_prop_bt_mouse_connect": "mouse", "qgn_prop_bt_printer": "printer",
    "qgn_prop_bt_printer_connect": "printer", "qgn_prop_bt_generic_dev": "bluetooth", "qgn_prop_bt_generic_dev_connect": "bluetooth",
    "qgn_prop_bt_misc": "bluetooth", "qgn_prop_bt_unknown": "bluetooth", "qgn_indi_bt_blocked": "ban",
    "qgn_indi_bt_paired_add": "key", "qgn_indi_bt_trusted_add": "shield-lock",
    # Contacts: number types
    "qgn_prop_nrtyp_home": "home", "qgn_prop_nrtyp_work": "briefcase", "qgn_prop_nrtyp_car": "car",
    "qgn_prop_nrtyp_assistant": "user", "qgn_prop_nrtyp_date": "calendar", "qgn_prop_nrtyp_home_div": "home",
    "qgn_prop_nrtyp_work_div": "briefcase", "qgn_prop_nrtyp_mobile_div": "device-mobile", "qgn_prop_nrtyp_phone_div": "phone",
    "qgn_prop_pb_thumb_unknown": "user", "qgn_prop_pb_comm_tab3": "phone", "qgn_prop_pb_topc": "star", "qgn_prop_pb_add_top": "star",
    # Calendar
    "qgn_prop_todo_done": "checkbox", "qgn_prop_todo_undone": "square", "qgn_indi_todo_high_add": "exclamation-mark",
    "qgn_indi_todo_low_add": "arrow-down", "qgn_indi_cdr_birthday_missed_new": "cake", "qgn_indi_cdr_meeting_missed_new": "users",
    "qgn_indi_cdr_reminder_missed_new": "bell", "qgn_indi_cdr_todo_undone_missed_new": "square",
    # small marks behind or before a list line
    "qgn_indi_mmc_add": "device-sd-card", "qgn_indi_phone_add": "device-mobile", "qgn_indi_attach_add": "paperclip",
    "qgn_indi_attachement_add": "paperclip", "qgn_indi_mce_attach": "paperclip", "qgn_indi_attach_gene": "paperclip",
    "qgn_indi_attach_audio": "microphone", "qgn_indi_attach_image": "photo", "qgn_indi_mce_priority_high": "exclamation-mark",
    "qgn_indi_mce_priority_low": "arrow-down", "qgn_indi_sett_protected_add": "lock", "qgn_indi_wifi_protected_add": "lock",
    "qgn_indi_wlan_secure_network_add": "lock", "qgn_indi_wlan_signal_low_add": "wifi-1", "qgn_indi_wlan_signal_med_add": "wifi-2",
    "qgn_indi_wlan_signal_good_add": "wifi", "qgn_indi_voice_add": "microphone", "qgn_prop_psln_active": "check",
    "qgn_prop_sub_current": "check", "qgn_prop_sub_marked": "check", "qgn_indi_log_missed_call_add": "phone-x",
    "qgn_indi_call_video_add": "video",
    # landmark categories
    "qgn_prop_lm_business": "briefcase", "qgn_prop_lm_church": "building-church", "qgn_prop_lm_communication": "antenna",
    "qgn_prop_lm_education": "school", "qgn_prop_lm_hotel": "bed", "qgn_prop_lm_outdoor": "trees", "qgn_prop_lm_people": "users",
    "qgn_prop_lm_public": "building-bank", "qgn_prop_lm_restaurant": "tools-kitchen-2", "qgn_prop_lm_shopping": "shopping-cart",
    "qgn_prop_lm_sightseeing": "camera", "qgn_prop_lm_sport": "ball-football", "qgn_prop_lm_transport": "bus",
    "qgn_prop_lm_area": "map-pin",
    # search
    "qgn_prop_search_contacts": "address-book", "qgn_prop_search_file_names": "folder", "qgn_prop_search_indevice_title": "search",
    # the tools of the photo editor
    "qgn_indi_imed_bright": "brightness", "qgn_indi_imed_contrast": "contrast", "qgn_indi_imed_sharpness": "focus-2",
    "qgn_indi_imed_crop": "crop", "qgn_indi_imed_frame": "frame", "qgn_indi_imed_negative": "color-filter",
    "qgn_indi_imed_bw": "circle-half", "qgn_indi_imed_sepia": "color-swatch", "qgn_indi_imed_posterize": "brush",
    "qgn_indi_imed_talkbb": "message-circle", "qgn_indi_imed_clipart": "sticker", "qgn_indi_imed_text": "typography",
    "qgn_indi_imed_eye": "eye", "qgn_indi_imed_rotate_left": "rotate", "qgn_indi_imed_rotate_right": "rotate-clockwise",
    "qgn_indi_imed_downple_super": "resize", "qgn_indi_imed_resize_super": "resize", "qgn_indi_imed_move_super": "arrows-move",
    # speed dial
    "qgn_graf_quick_one": "number-1", "qgn_graf_deva_quick_one": "number-1", "qgn_indi_qdial_one_add": "number-1",
    "qgn_graf_quick_two": "number-2", "qgn_graf_deva_quick_two": "number-2", "qgn_indi_qdial_two_add": "number-2",
    "qgn_graf_quick_three": "number-3", "qgn_graf_deva_quick_three": "number-3", "qgn_indi_qdial_three_add": "number-3",
    "qgn_graf_quick_four": "number-4", "qgn_graf_deva_quick_four": "number-4", "qgn_indi_qdial_four_add": "number-4",
    "qgn_graf_quick_five": "number-5", "qgn_graf_deva_quick_five": "number-5", "qgn_indi_qdial_five_add": "number-5",
    "qgn_graf_quick_six": "number-6", "qgn_graf_deva_quick_six": "number-6", "qgn_indi_qdial_six_add": "number-6",
    "qgn_graf_quick_seven": "number-7", "qgn_graf_deva_quick_seven": "number-7", "qgn_indi_qdial_seven_add": "number-7",
    "qgn_graf_quick_eight": "number-8", "qgn_graf_deva_quick_eight": "number-8", "qgn_indi_qdial_eight_add": "number-8",
    "qgn_graf_quick_nine": "number-9", "qgn_graf_deva_quick_nine": "number-9", "qgn_indi_qdial_nine_add": "number-9",
    "qgn_indi_qdial_add": "dialpad",
    # calls
    "qgn_indi_call_muted": "microphone-off", "qgn_indi_call_muted_callsta": "microphone-off", "qgn_indi_call_video_1": "video",
    "qgn_indi_call_video_2": "video", "qgn_indi_call_video_callsta": "video", "qgn_indi_call_video_callsta_1": "video",
    "qgn_indi_call_video_callsta_2": "video", "qgn_indi_button_video_share": "video", "qgn_indi_call_video_disconn": "video-off",
    "qgn_indi_call_video_callsta_disconn": "video-off", "qgn_indi_call_diverted": "phone-outgoing",
    "qgn_indi_call_cyphering_off": "lock-open", "qgn_indi_call_fax": "printer", "qgn_indi_call_line2": "number-2",
    "qgn_indi_call_data": "arrows-up-down", "qgn_indi_call_data_hscsd": "arrows-up-down", "qgn_indi_button_silence": "volume-off",
    "qgn_indi_dialer_internet": "world", "qgn_indi_dialer_voicemail": "mat_voicemail", "qgn_indi_missed_call_one": "phone-x",
    "qgn_indi_missed_call_two": "phone-x", "qgn_indi_missed_mess_one": "mail", "qgn_indi_missed_mess_two": "mail",
    "qgn_indi_als_line2_add": "number-2", "qgn_indi_poc_add": "microphone", "qgn_indi_earpiece": "ear",
    "qgn_indi_earpiece_active": "ear", "qgn_indi_earpiece_passive": "ear", "qgn_indi_earpiece_muted": "ear-off",
    "qgn_indi_mic": "microphone",
    # Music, the radio, Photos, Videos
    "qgn_indi_mup_repeat_one": "repeat-once", "qgn_graf_mup_npv_icon_repeatone": "repeat-once",
    "qgn_graf_mup_adtl_reorder_up": "arrow-up", "qgn_graf_mup_adtl_reorder_down": "arrow-down",
    "qgn_graf_mup_adtl_reorder_updown": "arrows-move-vertical", "qgn_graf_mup_adtl_chmrk_fr01": "check",
    "qgn_graf_mup_adtl_chmrk_fr02": "check", "qgn_graf_mup_adtl_chmrk_fr03": "check", "qgn_graf_mup_adtl_chmrk_fr04": "check",
    "qgn_indi_cam4_tb_mark": "check", "qgn_note_radio_jackmini": "headphones",
    "qgn_indi_ai_nt_music": "music", "qgn_indi_cam4_tb_upload": "upload", "qgn_indi_cam4_geotag_on": "map-pin",
    "qgn_indi_tb_new_album": "folder-plus", "qgn_indi_mg_tvscreen": "device-tv", "qgn_indi_gallery_edit_add": "pencil",
    "qgn_prop_photo_all_large": "photo", "qgn_prop_photo_album_large": "album", "qgn_prop_photo_calendar_large": "calendar",
    "qgn_prop_photo_tag_large": "tag", "qgn_prop_download_images": "download", "qgn_indi_vdc_rec_tv_add": "device-tv",
    "qgn_indi_vdc_video_new_add": "star",
    # Calendar
    "qgn_prop_cale_accepted": "circle-check", "qgn_prop_cale_rejected": "circle-x", "qgn_prop_cale_tentative": "help",
    "qgn_prop_cale_notanswered": "mail", "qgn_prop_cale_organizer": "user-star", "qgn_prop_cale_attendance": "users",
    "qgn_prop_cale_info": "info-circle", "qgn_stat_sync": "refresh", "qgn_indi_dst_add": "sun",
    # access points and connections
    "qgn_prop_set_conn_dest_default": "world", "qgn_prop_set_conn_dest_intranet": "building",
    "qgn_prop_set_conn_dest_operator": "antenna", "qgn_prop_set_conn_dest_add": "circle-plus",
    "qgn_prop_set_conn_dest_icon1": "star", "qgn_prop_set_conn_dest_icon2": "heart", "qgn_prop_set_conn_dest_icon3": "briefcase",
    "qgn_prop_set_conn_dest_icon4": "home", "qgn_prop_set_conn_dest_icon5": "flag", "qgn_prop_set_conn_dest_icon6": "bookmark",
    "qgn_prop_set_conn_wlan_easy": "wifi", "qgn_prop_wlan_easy": "wifi", "qgn_prop_snote_wlan_adhoc": "wifi",
    "qgn_prop_snote_wlan_infra": "wifi", "qgn_indi_wlan_sniffer_plugin_on": "wifi", "qgn_indi_wlan_sniffer_plugin_off": "wifi-off",
    "qgn_indi_wlan_sniffer_plugin_on_0": "wifi-0", "qgn_indi_wlan_sniffer_plugin_on_1": "wifi-1",
    "qgn_indi_default_conn_add": "star", "qgn_prop_wml_csd": "phone", "qgn_prop_wml_hscsd": "phone", "qgn_note_csd": "phone",
    "qgn_prop_network_2g": "signal-2g", "qgn_prop_network_3g": "signal-3g", "qgn_prop_cmon_gprs_suspended": "arrows-up-down",
    "qgn_indi_connection_always_add": "plug-connected", "qgn_indi_connection_on_add": "plug-connected",
    "qgn_indi_connection_on_roam_add": "plug-connected", "qgn_indi_connection_inactive_add": "plug",
    # memory, rights, locks, battery
    "qgn_indi_fmgr_ms_add": "device-sd-card", "qgn_indi_am_inst_mmc_add": "device-sd-card",
    "qgn_indi_browser_mmc_add": "device-sd-card", "qgn_indi_memc_mass_add": "device-sd-card",
    "qgn_indi_mmc_marked_add": "device-sd-card", "qgn_indi_xhtml_mmc": "device-sd-card", "qgn_prop_mmc_non": "device-sd-card",
    "qgn_prop_memc_ms_tab": "device-sd-card", "qgn_prop_mmc_locked": "lock", "qgn_graf_phone_locked": "lock",
    "qgn_indi_org_icon_locked": "lock", "qgn_indi_am_inst_no_add": "x", "qgn_indi_drm_rights_add": "key",
    "qgn_indi_drm_rights_exp_add": "key-off", "qgn_indi_midp_untrusted": "shield-off",
    "qgn_prop_battery_ps_activate": "battery-eco", "qgn_prop_battery_ps_deactivate": "battery-eco", "qgn_prop_usb": "usb",
    "qgn_note_bt_popup": "bluetooth", "qgn_note_bt_popup_2": "bluetooth", "qgn_note_bt_popup_3": "bluetooth",
    "qgn_graf_screencalib": "crosshair", "qgn_graf_screencalib_1": "crosshair", "qgn_graf_screencalib_2": "crosshair",
    "qgn_graf_screencalib_3": "crosshair", "qgn_graf_screencalib_4": "crosshair", "qgn_graf_screencalib_5": "crosshair",
    # Messaging: the group headings of a sorted list (as they are, closed, open, with unread messages), marks
    "qgn_prop_mce_sub_sender": "user", "qgn_prop_mce_sub_sender_collapsed": "user", "qgn_prop_mce_sub_sender_expanded": "user",
    "qgn_prop_mce_sub_sender_unread": "user", "qgn_prop_mce_sub_subject": "abc", "qgn_prop_mce_sub_subject_collapsed": "abc",
    "qgn_prop_mce_sub_subject_expanded": "abc", "qgn_prop_mce_sub_subject_unread": "abc", "qgn_prop_mce_sub_time": "clock",
    "qgn_prop_mce_sub_time_collapsed": "clock", "qgn_prop_mce_sub_time_expanded": "clock", "qgn_prop_mce_sub_time_unread": "clock",
    "qgn_prop_mce_sub_size": "database", "qgn_prop_mce_sub_size_collapsed": "database",
    "qgn_prop_mce_sub_size_expanded": "database", "qgn_prop_mce_sub_type": "category",
    "qgn_prop_mce_sub_type_collapsed": "category", "qgn_prop_mce_sub_type_expanded": "category",
    "qgn_prop_mce_mail_fet_rea_del": "trash", "qgn_prop_mce_sms_info": "info-circle", "qgn_prop_mce_mms_info": "info-circle",
    "qgn_prop_mce_template": "file-text",
    # files, contacts, lists
    "qgn_prop_fmgr_file_apps": "apps", "qgn_prop_fmgr_file_game": "device-gamepad-2", "qgn_prop_fmgr_file_compo": "music",
    "qgn_prop_fmgr_file_gms": "photo", "qgn_prop_fmgr_dyc_logos": "photo", "qgn_prop_file_swf": "movie", "qgn_prop_hl_file": "file",
    "qgn_prop_cp_opti_joystick": "device-gamepad", "qgn_prop_nrtyp_sim_contact": "device-sim", "qgn_prop_nrtyp_sdn": "device-sim",
    "qgn_prop_nrtyp_pager": "device-mobile-message", "qgn_prop_nrtyp_poc": "microphone", "qgn_prop_nrtyp_swis": "video",
    "qgn_prop_nrtyp_voip_div": "world", "qgn_prop_cmail_contacts_group": "users",
    "qgn_prop_cmail_action_conf_service": "phone-calling", "qgn_prop_cmail_action_postcard": "mail",
    "qgn_indi_cmail_action_arrow_right": "chevron-right", "qgn_prop_blid_waypoint": "map-pin", "qgn_indi_find_glass_pinb": "search",
    "qgn_indi_adapt_search_backspace": "backspace", "qgn_indi_col_super": "chevron-right", "qgn_indi_hl_col_super": "chevron-right",
    "qgn_indi_exp_super": "chevron-down", "qgn_indi_hl_exp_super": "chevron-down",
}
ART_ALIASES.update(LINE_ALIASES)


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
    elif "currentColor" in svg and stem.startswith("qgn_indi_signal_") and ART_ALIASES.get(stem, "").startswith("signal-"):
        # the letters G / E / 3G / H cover the middle of the 24 grid only: the 14 units around them fill the small place beside the bars.
        # A digit and a letter are 13 units wide (5..18) and get 15 units: the place can begin a pixel left of the display's edge
        box, at = (15, (-4.0, -4.5)) if ART_ALIASES[stem][-2].isdigit() else (14, (-5.0, -5.0))
        svg = svgnorm.normalize(svg.replace("currentColor", "#000000"), at)
        svg = re.sub(r'width="24"\s+height="24"\s+viewBox="0 0 24 24"', 'width="%d" height="%d" viewBox="0 0 %d %d"' % ((box,) * 4), svg, count=1)
    elif "currentColor" in svg:
        svg = svg.replace("currentColor", LINE_COLOUR if stem in LINE_ALIASES else "#000000")
        # the NVG encoder drops a path with an arc: Tabler's rounded corners are all arcs
        svg = svgnorm.normalize(svg, (-STAT_CROP, -STAT_CROP) if stem.startswith("qgn_stat_") else (0.0, 0.0))
        if stem.startswith("qgn_stat_"):
            svg = re.sub(r'stroke-width="2"', 'stroke-width="%s"' % STAT_STROKE, svg, count=1)
            svg = re.sub(r'width="24"\s+height="24"\s+viewBox="0 0 24 24"',
                         'width="%d" height="%d" viewBox="0 0 %d %d"' % ((STAT_BOX,) * 4), svg, count=1)
    else:
        return
    with open(dst, "w", encoding="utf-8", errors="surrogateescape", newline="") as fh:
        fh.write(svg)


def _drop_undeclared(dst: str) -> None:
    """An editor's private tags and attributes (sodipodi:namedview) without the xmlns that declares their prefix are no
    well-formed XML, and the encoder refuses the whole drawing (podcatcher's add_feed.svg). They draw nothing: dropped."""
    with open(dst, encoding="utf-8", errors="surrogateescape") as fh:
        svg = fh.read()
    clean = svg
    for prefix in sorted(set(re.findall(r"</?([A-Za-z_][\w.-]*):", svg))):
        if re.search(r"\bxmlns:%s\s*=" % re.escape(prefix), svg):
            continue
        tag = re.escape(prefix) + r":[\w.-]+"
        clean = re.sub(r"</?%s(?:\s[^<>]*)?>" % tag, "", clean)
        clean = re.sub(r"\s%s\s*=\s*(?:\"[^\"]*\"|'[^']*')" % tag, "", clean)
    if clean != svg:
        with open(dst, "w", encoding="utf-8", errors="surrogateescape", newline="") as fh:
            fh.write(clean)


def copy_art(src: str, dst: str, stem: str) -> bool:
    """Stage one artwork SVG; frame slices (qgn_fr_*) lose the template's guide strokes. -> stripped?"""
    shutil.copyfile(src, dst)
    _drop_undeclared(dst)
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
        art = art_for(stem, idx)
        if art:
            copy_art(art, dst, stem)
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

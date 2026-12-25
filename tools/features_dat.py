# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""features_dat -- generate the Feature Manager ROM database Z:\\private\\10205054\\features.dat.

The real ROM build derives it from the feature database; we derive the same facts from
what the 2010 release ships:
  * s60_features.xml        FeatureName (the build macro) <-> UniqueRuntimeId
  * bldvariant.hrh          which of those macros the S60 product variant DEFINES
A feature is `supported` iff its macro is defined by the variant we compile with
(`cpp -dM` over .epoc32/include/variant/s60_variant.hrh) -- so runtime FeatureManager
answers agree with the compile-time #ifdefs in the binaries.

File format (featmgrfeatureregistry.cpp ValidateHeaderL/ReadFileL):
  u32 'feat' | u16 version=1 | u16 flags=0 | u32 nEntries | u32 nDSRs
  nEntries x { u32 uid, u32 flags (bit0 = supported), u32 data }
  nDSRs    x { u32 lowUid, u32 highUid }     (default-supported ranges; >= 1 or the
                                              server panics EPanicNoDSR)

    python3 tools/features_dat.py <out>
"""
import os
import re
import struct
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "emitter"))
import mmp as MMP  # noqa: E402

XML = os.path.join(MMP.BASE, "oss.FCL.sf.os.deviceplatformrelease", "foundation_system",
                   "sf_config", "config", "inc", "s60_features.xml")
DSR = [(0x10279806, 0x10281805)]      # the Symbian default supported range


# Build-time EXCLUDE macros whose feature the code asks for at run time under another name: the XML gives these macros no
# UniqueRuntimeId (they are not features of their own), but the runtime feature exists in the default supported range, so
# without an entry it would be "supported" whatever the product excludes. Defined = the components are not in the ROM =
# the feature is NOT supported (the XML's own default for each is "Defined").
#   SYMBIAN_EXCLUDE_LOCATION_MANAGEMENT -> NFeature::KLocationManagement 0x10279818: the location server (eposserver) asks it
#   at start-up and per position request; supported means the LBS root system (net gateway, registration status) runs.
EXCLUDE_MACRO_FEATURES = {"SYMBIAN_EXCLUDE_LOCATION_MANAGEMENT": 0x10279818}


def spec_entries(text: str, defined: set) -> dict:
    """{feature uid: 1 supported / 0 not} from the feature XML `text` and the macros the product variant defines."""
    entries = {}
    for spec in re.findall(r"<FeatureSpecification>(.*?)</FeatureSpecification>", text, re.S):
        name = re.search(r"<FeatureName>\s*([^<\s]+)", spec)
        uid = re.search(r"<UniqueRuntimeId>\s*(\d+)", spec)
        if name and uid:
            entries[int(uid.group(1))] = 1 if name.group(1) in defined else 0
    for macro, uid in EXCLUDE_MACRO_FEATURES.items():
        entries.setdefault(uid, 0 if macro in defined else 1)
    return entries


def main(out: str) -> None:
    r = subprocess.run([MMP.CPP, "-undef", "-nostdinc", "-x", "c", "-w", "-dM", "-E",
                        "-I", os.path.join(MMP.EPOC32, "include"),
                        # the case-insensitive fallback the compiles use (tools/casefix.py): bldvariant.hrh includes
                        # "ProductVariant.hrh", exported as productvariant.hrh -- on Linux nothing was defined
                        "-idirafter", os.path.join(MMP.BUILD, "casefix"), MMP.S60_VARIANT_HRH],
                       capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        sys.exit("features_dat: the variant headers do not preprocess:\n" + r.stderr[-2000:])
    defined = set(re.findall(r"^#define\s+(\w+)", r.stdout, re.M))
    text = open(XML, encoding="utf-8", errors="replace").read()
    entries = spec_entries(text, defined)
    # Ours, not in any 2010 header (UNRELEASED_FEATURES in emitter/components.py): the stock portrait QWERTY
    # (peninputgenericvkb impl 0x20026837). PH_PORTRAIT_QWERTY=0 leaves it off (ITU-T portrait only).
    entries[0x7FFF0001] = 0 if os.environ.get("PH_PORTRAIT_QWERTY") == "0" else 1
    # No ambient light sensor on our boards: Display settings show BRIGHTNESS --
    # s60_features.xml: __BRIGHTNESS_CONTROL (1072) "DefaultingOtherFeatures NOT __SERIES60_AMBIENT_LIGHT_SENSOR" (1529)
    entries[1072] = 1
    entries[1529] = 0
    # No IAD (Install Application Download) app on our boards. With KFeatureIdIAUpdate (30) on, Messages (mce) ran an IAD check from
    # an active object RunL; against the 2010 stub iaupdateapi (CIAUpdate::NewL always leaves KErrNotSupported) the scheduler error
    # handler popped "Messages: Feature is not supported" right after the main view drew. core now ships the real IAD client (its
    # checks complete with an error when the IAD app is missing), but off still = no IAD check at all.
    entries[30] = 0
    # KFeatureIdSeamlessLinks (1074): links into the device maker's download pages ("Download themes" in the Themes list and the
    # like). There is no such service, and the library that would open them is not in the images: the entries did nothing.
    entries[1074] = 0
    # KFeatureIdFfEmailFramework (135): the separate Mail program. The images have none (the release's is a Qt program); with the
    # feature on, Messages hides its own mailboxes, their settings and the wizard that sets one up, so there was no e-mail at all.
    entries[135] = 0
    # KFeatureIdEmailMceIntegration (126): Messages leaves the mailboxes to the mail program that a setting names, and the release's
    # setting names that same missing program: a mailbox set up by the user was not in the main list, there was no way back to it.
    entries[126] = 0
    blob = struct.pack("<IHHII", 0x74616566, 1, 0, len(entries), len(DSR))
    for uid in sorted(entries):
        blob += struct.pack("<III", uid, entries[uid], 0)
    for lo, hi in DSR:
        blob += struct.pack("<II", lo, hi)
    with open(out, "wb") as fh:
        fh.write(blob)
    print(f"features.dat: {len(entries)} features, {sum(entries.values())} supported, "
          f"{len(DSR)} DSR -> {out}")


if __name__ == "__main__":
    main(sys.argv[1])

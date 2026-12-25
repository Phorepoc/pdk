# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""The access rules of a generated central repository: python3 tests/crml2cenrep_test.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
from crml2cenrep import _policy  # noqa: E402


def rules(*pairs) -> str:
    return _policy([{"type": t, "capabilities": c} for t, c in pairs])


# two different read rules (imum_102071F1.crml): one stays, and "always" includes the other, in both orders
assert rules(("R", "ReadDeviceData"), ("W", "WriteDeviceData"), ("R", "AlwaysPass")) == "cap_rd=alwayspass cap_wr=WriteDeviceData"
assert rules(("R", "AlwaysPass"), ("R", "ReadDeviceData")) == "cap_rd=alwayspass"
# the same rule twice (widgetinstaller_1028281F.crml)
assert rules(("R", "ReadUserData"), ("R", "ReadUserData")) == "cap_rd=ReadUserData"
# read rules come first, several capabilities are separated by commas
assert rules(("W", "WriteDeviceData PowerMgmt"), ("R", "AlwaysPass")) == "cap_rd=alwayspass cap_wr=WriteDeviceData,PowerMgmt"
# a rule by program and one by capability stand side by side
assert _policy([{"type": "R", "sid": "0x100058C5", "capabilities": "ReadUserData"}]) == "sid_rd=0x100058C5 cap_rd=ReadUserData"
print("crml2cenrep: ok")

# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only
#
# Checks tools/byname_audit.py: a library that is only loaded by name and is in no ROM file fails, in 8-bit and 16-bit text; a
# listed one passes; a program of the source named without its ending fails; a line without a defined reason fails; images that cannot be found fail; tools/byname.allow itself is sound;
# a text a layer bans (registry/not_in_images.txt) fails, and so does a line there without a reason.
# Run: python3 pdk/tests/byname_audit_test.py
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, "..", "tools")


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def main() -> int:
    with tempfile.TemporaryDirectory() as build:
        os.environ["PHOREPOC_BUILD"] = build
        sys.path.insert(0, TOOLS)
        import byname_audit as BA

        assert not BA.load_allow()[1], "tools/byname.allow: %s" % BA.load_allow()[1]
        BA.BUILD = build
        BA.CORE, BA.ADAPTATION_REGISTRIES = build, [os.path.join(build, "layer", "registry")]
        BA.ALLOW = allow = os.path.join(build, "byname.allow")
        img = os.path.join(build, "x64img")
        write(os.path.join(img, "App.exe"), b"\0" * 7 + "z:\\sys\\bin\\Window{000a0000}.DLL".encode("utf-16-le") + b"\0\0")
        write(os.path.join(img, "euser.dll"), b"\0nothing\0")
        args = os.path.join(build, "rom", "p64work", "rom.args")

        def rom(*names):        # 64-bit args: plain names in the image folder
            write(args, "".join("Sys\\Bin\\%s=%s\n" % (n, n.lower()) for n in names).encode())

        def run(allowed="#reason open x\n", cmd="check"):
            write(allow, allowed.encode())
            BA.load_allow.__defaults__ = (allow,)
            sys.argv = ["byname_audit.py", cmd]
            return BA.main()

        rom("App.exe", "euser.dll")
        assert run() == 1, "a library in no ROM file must fail (16-bit text, version removed, any case)"
        assert run(cmd="report") == 0, "a report never fails"
        assert run("#reason open x\nwindow.dll open\n") == 0, "a listed name must pass"
        assert run("#reason open x\nwindow.dll other\n") == 1, "a reason that is not defined must fail"
        assert run("#reason open x\nwindow.dll open\nwindow.dll open\n") == 1, "a name listed twice must fail"
        write(os.path.join(img, "window.dll"), b"\0real\0")
        rom("App.exe", "euser.dll", "Window.dll")
        assert run() == 0, "a library that is in the ROM must pass"
        write(os.path.join(img, "euser.dll"), b"\1\2d\0" + "late.exe".encode("utf-16-le") + b"\0\0")
        assert run() == 1, "a name with a number in front of it that reads as a letter must fail while it is not listed"
        assert run("#reason open x\nlate.exe open\n") == 0, "the same name must pass when it is listed"
        write(os.path.join(img, "euser.dll"), b"\1\2d\0" + "window.dll".encode("utf-16-le") + b"\0\0")
        assert run() == 0, "the same with a library that is in the ROM must pass"
        write(os.path.join(img, "euser.dll"), b"\0load late.exe now\0")
        assert run() == 1, "an 8-bit name must fail"
        write(os.path.join(img, "euser.dll"), b"\0")
        write(os.path.join(build, "symbian", "pkg", "group", "helper.mmp"), b"target  HelpServer.exe\ntargettype exe\n")
        write(os.path.join(build, "symbian", "pkg", "tests", "t.mmp"), b"TARGET window1.exe\n")
        write(os.path.join(img, "euser.dll"), b"\0\0" + "window1".encode("utf-16-le") + b"\0\0")
        assert run() == 0, "a program of the tests is no server"
        write(os.path.join(img, "euser.dll"), b"\0\0" + "helpserver".encode("utf-16-le") + b"\0\0")
        assert run() == 1, "a program named without its ending must fail"
        assert run("#reason open x\nhelpserver.exe open\n") == 0, "a listed program must pass"
        write(os.path.join(img, "euser.dll"), b"\0")
        rom("App.exe", "euser.dll", "Window.dll", "gone.dll")
        assert run() == 1, "images that cannot be found must fail"
        rom("App.exe", "euser.dll", "Window.dll")
        ban = os.path.join(BA.ADAPTATION_REGISTRIES[0], "not_in_images.txt")
        write(ban, b"# a comment\nOLD-LIB-1 replaced by another\n")
        assert run() == 0, "a banned text that is in no image must pass"
        write(os.path.join(img, "window.dll"), b"\0the OLD-LIB-1 text\0")
        assert run() == 1, "a banned text in an image must fail"
        write(ban, b"NOREASON\n")
        assert run() == 1, "a banned text without a reason must fail"
    print("byname_audit_test: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())

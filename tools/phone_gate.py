# Copyright The Phorepoc Authors
# SPDX-License-Identifier: AGPL-3.0-only

"""phone_gate -- the regression gate after a push to a phone: PASS only if the running image is a recorded pipeline build
and the UI behaves (no white frames, GPU composition up, real transition effects). Run it after every push, before
reporting a phone result; it drives the phone through PhoneLab's REST API.

    python3 tools/phone_gate.py --device <PhoneLab device id> [--api http://127.0.0.1:8737] [--quick]
    (or PHONE_GATE_DEVICE=<id> in the environment)

Checks:
  1. provenance  the last push into this boot carried a build record without local changes (PhoneLab's push result)
  2. markers     this boot reached the home screen, "wfc gpu: GPU composition up", the real transition effects
                 (CGfxTransAdapterTfx), the display's frame log (the [mon] line's frames= counter), and the SSM non-critical
                 list ran to the board's commands (phvolume started: a list that waits for a start-up key forever fails here)
  3. scenario    menu open + scrolling + back, screen off, a tap on the dark screen, screen on; during it the display
                 driver's frame log must report no WHITE frame after a non-white one, and the frame a screen-on shows
                 must not be mostly white
Exit 0 = PASS, 1 = FAIL (each failed check printed), 2 = PhoneLab unreachable.
"""
import argparse
import http.client
import json
import os
import re
import sys
import time
import urllib.parse


class Lab:
    """PhoneLab's REST API. http.client and not urllib: urllib asks for "Connection: close", and a filter between two programs of one
    computer (a virus scanner, an ad blocker) can cut such an answer short."""

    def __init__(self, api, dev):
        self.url, self.dev = urllib.parse.urlsplit(api.rstrip('/')), dev

    def ask(self, method, path, body=None, timeout=60):
        c = http.client.HTTPConnection(self.url.hostname, self.url.port or 80, timeout=timeout)
        try:
            c.request(method, '%s/api/devices/%s%s' % (self.url.path, self.dev, path), body,
                      {'Content-Type': 'application/json'} if body is not None else {})
            r = c.getresponse()
            return r.status, r.read()
        finally:
            c.close()

    def get(self, path, **q):
        path = ('/' + path if path else '') + ('?' + urllib.parse.urlencode(q) if q else '')
        for left in range(4, -1, -1):  # reading changes nothing: a lost connection is tried again
            try:
                status, body = self.ask('GET', path)
                break
            except (OSError, http.client.HTTPException):
                if not left:
                    raise
                time.sleep(0.5)
        if status >= 400:
            raise OSError('HTTP %d for %s' % (status, path))
        return json.loads(body)

    def op(self, name, **args):  # (once only: a lost connection does not say whether it ran)
        return json.loads(self.ask('POST', '/ops/' + name, json.dumps(args).encode(), 300)[1] or b'{}')

    def lines(self, after=0, any_=None, limit=2000):
        q = {'boot': 'current', 'limit': limit}
        if after:
            q['after'] = after
        if any_:
            q['any'] = '|'.join(any_)
        return self.get('lines', **q)

    def mark(self):
        out = self.lines(limit=1)
        return out[-1]['id'] if out else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--api', default='http://127.0.0.1:8737')
    ap.add_argument('--device', default=os.environ.get('PHONE_GATE_DEVICE'),
                    help='the PhoneLab device id (default: $PHONE_GATE_DEVICE)')
    ap.add_argument('--quick', action='store_true', help='markers + provenance only, no scenario')
    a = ap.parse_args()
    if not a.device:
        ap.error('which phone? --device <PhoneLab device id> or PHONE_GATE_DEVICE')
    lab = Lab(a.api, a.device)
    fails = []

    try:
        dev = lab.get('')
    except Exception as e:  # noqa: BLE001 -- any transport error = unreachable
        print('phone_gate: PhoneLab unreachable: %s' % e)
        return 2
    boot = (dev.get('health') or {}).get('boot') if isinstance(dev, dict) else None
    print('phone_gate: %s boot %s' % (a.device, boot))

    # 1. provenance: the newest push, and whether this boot came after it
    # (page back through the op history: a long test session -- taps, keys, file transfers -- puts the push itself far
    # behind the newest page; bounded at 250 pages)
    pushes, before = [], None
    for _ in range(250):
        page = lab.get('history', limit=200, **({'before': before} if before else {}))
        page = page.get('items', page) if isinstance(page, dict) else page
        if not page:
            break
        pushes = [h for h in page if h.get('op') == 'push' and isinstance(h.get('result'), dict)]
        if pushes:
            break
        before = min(h['id'] for h in page)
    if not pushes:
        fails.append('provenance: no push in the recent history')
    else:
        prov = pushes[0]['result'].get('provenance')
        if not isinstance(prov, dict):
            fails.append('provenance: the last push carried no build record (an unverified kernel image)')
        else:
            print('  build: board %s, %s' % (prov.get('board'), ', '.join('%s %s' % (k, v[:9]) for k, v in
                                                                         sorted(prov.get('repos', {}).items()))))
            # PhoneLab accepts experiments (local changes on a current base); a result needs the pipeline's clean build
            if prov.get('dirty'):
                ch = prov.get('changes') or {}
                fails.append('provenance: built with local changes in %s (an experiment, not a pipeline image)' %
                             ', '.join('%s (%d files, diff %s)' % (r, len((ch.get(r) or {}).get('files') or []),
                                                                  (ch.get(r) or {}).get('diff', '?'))
                                       for r in prov['dirty']))

    # 1b. the slot: PhoneLab's boot record (its "slot" comes from the kernel's [slot] line). A re-armed trial boot prints no
    # such line, and a boot whose early log was lost on the link has none either, so an unknown slot passes when the boot
    # started after the newest push/rearm and shows no "running slot A" (the golden fallback always says so); A fails.
    try:
        rec = next((b for b in lab.get('boots', limit=20) if b.get('id') == boot), None)
    except Exception:  # noqa: BLE001
        rec = None
    slot = (rec or {}).get('slot', '')
    if slot == 'A':
        fails.append('slot: this boot runs the golden slot A, not the pushed image')
    elif slot != 'B':
        hist = lab.get('history', limit=2000)
        hist = hist.get('items', hist) if isinstance(hist, dict) else hist
        armed = [h for h in hist if h.get('op') in ('push', 'rearm') and not h.get('error')]
        started = (rec or {}).get('started', 0)
        if lab.lines(any_=['running slot A'], limit=1):
            fails.append('slot: "running slot A" in this boot (the golden fallback)')
        elif not rec or not armed or max(h.get('ts', 0) for h in armed) > started:
            fails.append('slot: unknown, and no push/rearm before this boot')
        else:
            print('  slot: not in the log (re-armed trial or early log lost); boot %s follows a push/rearm, no slot A line' % boot)

    # 2. markers of this boot
    need = {
        'home screen': 'homescreen=1',
        # (either line: the start-up line or the composer's per-frame report -- a serial line can arrive garbled)
        # (or the fastpath: a lone UI layer -- the Classic home screen -- is posted as is and never starts the GPU composer)
        # (or the CPU path: with the GPU renderer off (Classic) a scene of several layers -- Etesian's Home -- is composed
        # by the CPU, which libwfc says once)
        'GPU composition': ('wfc gpu: GPU composition up', 'wfc gpu: composition ', 'wfc: fastpath', 'wfc: CPU composition'),
        'transition effects (real gfxtransadapter)': 'CGfxTransAdapterTfx',
        'display frame log': 'white-flashes=',
    }
    # (right after a push the boot is still settling: the frame log's first [mon] line comes ~30 s after the home screen)
    for _ in range(12):
        if lab.lines(any_=['white-flashes='], limit=1):
            break
        time.sleep(5)
    # The SSM non-critical list: its first commands wait for KPSIdlePhase1Ok / KPSPhonePhase1Ok (WaitPsKeyExact, no time-out),
    # so when one key is never published nothing after them starts (watcher, schexe, lockapp, taskswitcher, the board's
    # commands) while the UI looks normal and every marker above is present (an intermittent stall). phvolume is one of the
    # board's commands after that list's waits: it must start, in the minute after the home screen. The 64-bit kernel logs no
    # process starts: there it is the menu warm-up, the command right before it, which reports itself.
    listdone = ('create phvolume.exe', '[menuwarm] started')
    for _ in range(18):
        if lab.lines(any_=listdone, limit=1):
            break
        time.sleep(5)
    need['start-up list completed (phvolume started)'] = listdone
    alts = {what: (v if isinstance(v, tuple) else (v,)) for what, v in need.items()}
    got = lab.lines(any_=[a for v in alts.values() for a in v], limit=5000)
    for what, v in alts.items():
        if not any(a in l['text'] for l in got for a in v):
            fails.append('marker missing: %s ("%s")' % (what, '" or "'.join(v)))

    # panics: the kernel's thread-death report (thread=..., exit type 2 = panic). A dead window-server thread left the
    # screen black on 2026-10-28 while every marker above was present.
    deaths = lab.lines(any_=["thread='", 'exit type=', 'category='], limit=5000)
    thread = None
    for l in deaths:
        t = l['text']
        mm = re.search(r"thread='([^']*)'", t)
        if mm:
            thread = mm.group(1)
        elif 'exit type=0x00000002' in t and thread:
            fails.append('panic: %s' % thread)
            thread = None

    # 3. the scenario, watched by the frame log
    if not a.quick:
        # the frame count before the scenario: the [mon] line comes only when something changed, so the first one after the
        # scenario's start may already hold the final count
        total = re.compile(r'^\s*frames=(0x[0-9a-fA-F]+)')
        base = [int(x.group(1), 16) for x in (total.match(l['text']) for l in lab.lines(any_=['frames='], limit=3000)) if x]
        m = lab.mark()
        steps = [('key', dict(key='menu')), ('sleep', 2),
                 ('swipe', dict(x1=180, y1=520, x2=180, y2=140, ms=250)), ('sleep', 1),
                 ('swipe', dict(x1=180, y1=140, x2=180, y2=520, ms=250)), ('sleep', 1),
                 ('swipe', dict(x1=180, y1=520, x2=180, y2=140, ms=120)), ('sleep', 1),
                 ('key', dict(key='rsk')), ('sleep', 2),
                 ('key', dict(key='power')), ('sleep', 4),           # short power press: the screen off
                 ('touch', dict(x=210, y=420)), ('sleep', 2),        # a tap on the dark screen
                 ('key', dict(key='power')), ('sleep', 4)]           # the screen on
        for kind, arg in steps:
            if kind == 'sleep':
                time.sleep(arg)
            else:
                r = lab.op(kind, **arg)
                if r.get('error'):
                    fails.append('scenario: %s %s failed: %s' % (kind, arg, r['error']))
        time.sleep(6)                                               # the next [mon] line
        # (the kernel prints every hex value on a line of its own: a record = its header line + the value lines after it)
        frame = lab.lines(after=m, any_=['[EKERN][frame]', 'frames=', ' white%=', ' black%='], limit=1000)
        etesian = bool(lab.lines(any_=['chosen etesian'], limit=1))
        counts, woke, rec = base[-1:], 0, None
        for l in frame:
            t = l['text']
            if 'WHITE frame' in t:
                fails.append('white frame: %s' % t.strip())
            # a frame's own number is a count too: the total comes every 5 s only when something else changed, and a scenario between
            # two of them looked like 0 frames
            mm = re.search(r'\[frame\].*#(0x[0-9a-fA-F]+)', t)
            if mm:
                counts.append(int(mm.group(1), 16))
            if 'first frame after screen-on' in t:
                woke += 1
                rec = {}
                continue
            mm = re.search(r' (white|black)%=(0x[0-9a-fA-F]+)', t)
            if mm and rec is not None:
                rec[mm.group(1)] = int(mm.group(2), 16)
                if len(rec) == 2:
                    if rec['white'] >= 85:
                        fails.append('the screen came on showing a white frame (white %d%%)' % rec['white'])
                    # (Etesian's lock screen is black by design -- clock, date and a hint line: ~99 %; only a screen
                    # with nothing on it fails there)
                    if rec['black'] >= (100 if etesian else 98):
                        fails.append('the screen came on BLACK (black %d%%): the UI is not drawing' % rec['black'])
                    rec = None
                continue
            mm = re.search(r'frames=(0x[0-9a-fA-F]+)', t)
            if mm and 'active second' not in t:                     # (that line counts one second's frames, not all)
                counts.append(int(mm.group(1), 16))
        # the frame log must have SEEN the scenario, or the checks above prove nothing. Classic has no transition effects:
        # menu in, menu out, screen off and on change the picture a handful of times (8 on boot 1925); Alfred animates them
        rend = lab.lines(any_=['UI renderer key 4'], limit=5)
        classic = any('CLASSIC render stages' in l['text'] for l in rend)
        print('  renderer: %s' % ('Classic' if classic else 'Alfred'))
        seen = max(counts) - counts[0] if len(counts) >= 2 else 0
        if seen < (5 if classic else 10):
            fails.append('frame log saw only %d frames during the scenario (not sampling what the panel shows?)' % seen)
        if not woke:
            fails.append('no "first frame after screen-on" line: the wake was not observed')
        print('  scenario: %d frames sampled, %d wake(s), %d frame-log lines' % (seen, woke, len(frame)))

    for f in fails:
        print('  FAIL ' + f)
    print('phone_gate: %s' % ('PASS' if not fails else 'FAIL (%d)' % len(fails)))
    return 0 if not fails else 1


if __name__ == '__main__':
    sys.exit(main())

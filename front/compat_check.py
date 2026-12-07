#!/usr/bin/env python3
"""Summarize an iReTune front log for a compatibility report.

Reads ntsp_front.log (or stdin) and prints a pasteable summary. IP addresses and MACs are
stripped. Usage:

    python compat_check.py                  # front/ntsp_front.log next to this file
    python compat_check.py path/to/log
    python compat_check.py --selftest
"""
import os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
IP_RE = re.compile(r'\b(?:\d{1,3}\.){3}\d{1,3}\b')
IP6_RE = re.compile(r'(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4}|(?:[0-9a-fA-F]{0,4}:){1,6}:[0-9a-fA-F]{0,4}')
MAC_RE = re.compile(r'\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b')
TIME_RE = re.compile(r'^(\d{2}:\d{2}:\d{2})\b')
HEX_BYTE = re.compile(r'\b([0-9a-fA-F]{2})\b')

def redact(s):
    s = IP_RE.sub('[ip]', s)
    s = IP6_RE.sub('[ip]', s)
    s = MAC_RE.sub('[mac]', s)
    return s

def _ascii_from_hex_tail(line, skip_opcode_bytes=4):
    """Decode NUL-terminated ASCII from a `<< CMND op=... aa bb cc ...` hex dump."""
    m = re.search(r'op=0x[0-9a-f]+\s+len=\d+\s+(.*)$', line, re.I)
    if not m: return None
    raw = m.group(1).split('..', 1)[0]
    try:
        b = bytes(int(x, 16) for x in raw.split() if HEX_BYTE.fullmatch(x))
    except ValueError:
        return None
    if len(b) <= skip_opcode_bytes: return None
    return b[skip_opcode_bytes:].split(b'\0', 1)[0].decode('latin-1', 'replace').strip() or None

def summarize(text):
    lines = text.splitlines()
    first = last = None
    discovery = sessions = 0
    lists = infos = selects = status_playing = track_pushes = 0
    standby_pauses = standby_reconnects = 0
    client_name = product_id = firmware_id = proto = shell = logic = None
    login_ok = False
    for line in lines:
        tm = TIME_RE.match(line)
        if tm:
            first = first or tm.group(1)
            last = tm.group(1)
        if 'ntsp_shell' in line and 'starting' in line:
            m = re.search(r'ntsp_shell (\S+) starting', line)
            if m: shell = m.group(1)
        if 'logic loaded' in line:
            m = re.search(r'logic loaded \([^)]+\): (\S+)', line)
            if m: logic = m.group(1)
        if 'discovery from' in line or 'discovery on udp' in line:
            if 'discovery from' in line: discovery += 1
        if 'CMND connect' in line:
            sessions += 1
        if '  client name ' in line:
            m = re.search(r"client name '([^']*)'", line) or re.search(r'client name "([^"]*)"', line)
            if m: client_name = m.group(1)
        elif re.search(r'op=0xe\b', line):
            n = _ascii_from_hex_tail(line)
            if n: client_name = n
        if '  product id ' in line:
            m = re.search(r'product id ([0-9A-Fa-f]+)', line)
            if m: product_id = m.group(1)
        if '  firmware id ' in line:
            m = re.search(r'firmware id ([0-9A-Fa-f]+)', line)
            if m: firmware_id = m.group(1)
        if '>> Version' in line:
            m = re.search(r'Version (0x[0-9a-fA-F]+|[0-9a-fA-F]+)', line)
            if m:
                v = m.group(1)
                proto = v if v.lower().startswith('0x') else ('0x' + v)
        if 'receiver logged in' in line or 'receiver login' in line or 'receiver back after standby' in line:
            login_ok = True
        if '>> list ' in line: lists += 1
        if '>> info ' in line: infos += 1
        if '>> select ok' in line or 'SELECT base=' in line: selects += 1
        if 'receiver status 1' in line: status_playing += 1
        if 'PLAY push' in line and ('track change' in line or 'spotify playing' in line or 'pause/resume' in line or 'receiver login' in line or 'post-standby' in line):
            track_pushes += 1
        elif 'PLAY push' in line:
            track_pushes += 1
        if 'standby pause:' in line: standby_pauses += 1
        if 'receiver back after standby' in line:
            standby_reconnects += 1
            login_ok = True
        elif 'post-standby: receiver playing' in line:
            login_ok = True
            if standby_reconnects == 0: standby_reconnects += 1
    def yn(n):
        return 'yes (%d)' % n if n else 'no'
    out = []
    out.append('iReTune compatibility summary')
    out.append('Front: %s / %s' % (shell or 'unknown', logic or 'unknown'))
    if first and last:
        out.append('Log span: %s – %s (front host clock)' % (first, last))
    out.append('Receiver name (from login): %s' % (client_name or 'not seen'))
    if product_id: out.append('Product id: %s' % product_id)
    if firmware_id: out.append('Firmware id: %s' % firmware_id)
    out.append('Protocol version (server reply): %s' % (proto or 'not seen'))
    out.append('Discovery replies: %s' % yn(discovery))
    out.append('Login/connect: %s, %s' % ('yes' if login_ok or sessions else 'no', yn(sessions).replace('yes ', '') + ' sessions' if sessions else '0 sessions'))
    # cleaner sessions line
    out[-1] = 'Login/connect: %s (%d session%s)' % ('yes' if (login_ok or sessions) else 'no', sessions, '' if sessions == 1 else 's')
    out.append('List / info / select: %s / %s / %s' % (yn(lists), yn(infos), yn(selects)))
    out.append('Playback status (playing): %s' % yn(status_playing))
    out.append('Track-text / play pushes: %s' % yn(track_pushes))
    out.append('Standby pause: %s' % yn(standby_pauses))
    out.append('Standby reconnect: %s' % yn(standby_reconnects))
    return redact('\n'.join(out) + '\n')

SAMPLE = """\
10:00:00 ntsp_shell shell-1 starting: cmnd 60096 push 60097 udp True name MyPC backend http://192.168.0.10:8097 logic ntsp_logic.py
10:00:01 logic loaded (startup): logic-2026-12-06l
10:00:02 discovery from ('192.168.0.50', 2049) -> replied #1
10:00:03 CMND connect ('192.168.0.50', 2048) conn 1
10:00:03 << CMND op=0xe len=68 0e 00 00 00 54 58 2d 4e 52 38 30 31 00 00 00 00
10:00:03   client name 'TX-NR801'
10:00:03   >> Version 0x2073b
10:00:06 receiver logged in; Spotify playing
10:00:07   >> PLAY push #1 id=2 (receiver login) -> "Song" / "Artist"
10:00:07   >> list "Song" / "Artist"
10:00:07   >> info size=2000000000
10:00:07   >> select ok
10:00:08   receiver status 1 (1=playing 2=idle)
11:00:00 standby pause: b'{ }'
11:00:30 CMND connect ('192.168.0.50', 2048) conn 2
11:00:33 receiver back after standby pause -> activate+play
11:00:34 post-standby: receiver playing; one display re-push in 5 s (id=2, no bump)
11:00:35 leftover fe80::1 00:11:22:33:44:55 should vanish
"""

def _selftest():
    s = summarize(SAMPLE)
    r = redact('addr 192.0.2.10 fe80::1 00:11:22:33:44:55')
    assert '[ip]' in r and '[mac]' in r and '192.0.2' not in r and 'fe80' not in r and '00:11:22' not in r, r
    assert '192.168' not in s
    assert 'TX-NR801' in s
    assert 'shell-1 / logic-2026-12-06l' in s
    assert 'Login/connect: yes (2 sessions)' in s
    assert 'Discovery replies: yes (1)' in s
    assert 'List / info / select: yes (1)' in s or 'yes (1) / yes (1) / yes (1)' in s
    assert 'Playback status (playing): yes (1)' in s
    assert 'Standby reconnect: yes' in s
    assert 'Log span: 10:00:00 – 11:00:35' in s, s
    assert 'fe80' not in s and '00:11:22:33:44:55' not in s
    assert 'Standby reconnect: yes (1)' in s
    assert '0x2073b' in s.lower()
    print(s)
    print('SELFTEST PASS')

def main(argv):
    if '--selftest' in argv:
        _selftest(); return 0
    path = next((a for a in argv[1:] if not a.startswith('-')), None)
    if path is None:
        path = os.path.join(HERE, 'ntsp_front.log')
    if path == '-':
        text = sys.stdin.read()
    else:
        try:
            text = open(path, encoding='utf-8', errors='replace').read()
        except OSError as e:
            print('could not read %s: %s' % (path, e), file=sys.stderr); return 2
    if not text.strip():
        print('log is empty: %s' % path, file=sys.stderr); return 1
    sys.stdout.write(summarize(text))
    return 0

if __name__ == '__main__':
    raise SystemExit(main(sys.argv))

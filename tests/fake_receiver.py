#!/usr/bin/env python3
"""Fake TX-NR801 for ntsp_front tests: logs in, then behaves like the receiver: on every PLAY push it does
list -> info -> select -> reads from 0; reads at ~40 KB/s. Usage: host cport pport secs [out.mp3]"""
import socket, struct, sys, time, threading
host = sys.argv[1]; cport = int(sys.argv[2]); pport = int(sys.argv[3]); secs = float(sys.argv[4]); out = sys.argv[5] if len(sys.argv) > 5 else None
V = 0x00010500
def fr(body, seq=0): return b'NTSP' + struct.pack('<5I', V, 0x18, len(body), seq, 5) + body
def rx(s):
    h = b''
    while len(h) < 24:
        c = s.recv(24 - len(h))
        if not c: raise ConnectionError('closed')
        h += c
    ln, kind = struct.unpack_from('<I', h, 12)[0], struct.unpack_from('<I', h, 20)[0]
    b = b''
    while len(b) < ln:
        c = s.recv(ln - len(b))
        if not c: raise ConnectionError('closed')
        b += c
    return kind, b
c = socket.create_connection((host, cport)); p = socket.create_connection((host, pport))
lk = threading.Lock()
def op(body, s=c):
    with lk: s.sendall(fr(body)); return rx(s)[1]
t0 = time.time()
def say(*a): print('%6.1f' % (time.time() - t0), *a, flush=True)
op(struct.pack('<I', 0xe) + b'TX-NR801/FAKE'.ljust(64, b'\0')); op(struct.pack('<I', 0x800)); op(struct.pack('<I', 0x600))
p.sendall(fr(struct.pack('<II', 0x601, 0))); rx(p)
op(struct.pack('<II', 9, 0x020B0001)); op(struct.pack('<II', 0xa, 2)); op(struct.pack('<II', 0xb, 45))
say('logged in')
state = {'pos': None, 'gen': 0, 'pushes': 0}
def start():
    lst = op(struct.pack('<III', 3, 0, 1) + b'SONGID=1'.ljust(256, b'\0'))
    t = lst[8 + 0x14:8 + 0x34].split(b'\0')[0].decode('latin-1'); a = lst[8 + 0x34:8 + 0x54].split(b'\0')[0].decode('latin-1')
    op(struct.pack('<II', 5, 1)); op(struct.pack('<II', 4, 1) + bytes(256)); op(struct.pack('<III', 6, 2_000_000_000 - 128, 3))
    h = op(struct.pack('<III', 6, 0, 10))[4:]
    say('PLAY -> display "Admin: %s/%s"  head %s' % (t, a, h[:4].hex()))
    op(struct.pack('<II', 0xa, 1)); state['pos'] = 0; state['gen'] += 1
def pushes():
    while True:
        try: k, b = rx(p)
        except Exception as e: say('PUSH closed', e); return
        if k == 3: say('ping'); op(struct.pack('<I', 0x700)); continue
        typ = struct.unpack_from('<I', b, 12)[0] if len(b) >= 16 else None
        state['pushes'] += 1; say('push kind %d type %s' % (k, hex(typ) if typ is not None else None))
        if typ == 0x12: threading.Thread(target=start, daemon=True).start()
threading.Thread(target=pushes, daemon=True).start()
f = open(out, 'wb') if out else None; nbytes = 0; gaps = 0; last = time.time()
while time.time() - t0 < secs:
    if state['pos'] is None: time.sleep(0.1); continue
    t1 = time.time(); d = op(struct.pack('<III', 6, state['pos'], 4096))[4:]; dt = time.time() - t1
    if dt > 1.0: gaps += 1; say('slow read %.1f s' % dt)
    if f: f.write(d)
    state['pos'] += len(d); nbytes += len(d)
    time.sleep(max(0, 4096 / 40000 - (time.time() - t1)))
say('done: pushes %d, plays %d, read %d B (%.1f KB/s), slow reads %d' % (state['pushes'], state['gen'], nbytes, nbytes / (time.time() - t0) / 1024, gaps))

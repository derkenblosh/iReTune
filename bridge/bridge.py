#!/usr/bin/env python3
# iReTune originally created by derkenblosh — https://github.com/derkenblosh/iReTune — Support: https://ko-fi.com/derkenblosh
# Additional terms under GPL-3.0 Section 7(b): preserve the attribution line above, unmodified,
# in source headers, the README, and any Appropriate Legal Notices. See ADDITIONAL-TERMS.md.
"""iReTune bridge: Spotify Connect for Onkyo Net-Tune receivers (TX-NR801 tested).

Spotify Soloist (official headless Spotify Connect player, WebSocket API on 127.0.0.1) -> PulseAudio null sink
"onkyo" -> parec of onkyo.monitor -> real-time paced S16LE PCM (silence when paused)
-> ffmpeg/LAME MP3 320k CBR -> ring buffer -> NTSP (Onkyo Net-Tune) server that offers ONE track, "Spotify",
whose reads are served from the live MP3 stream.

NTSP behaviour was worked out for interoperability from live TX-NR801 captures (see docs/NOTES.md, Provenance): 128-byte discovery reply, login ops, 60 s keepalive, GetInfo reply [u32 off][u32 size][256B ID3v1],
admin-style SRQ type 0x12 "play" push (kind 0, seq 0) on the PUSH socket.
"""
import json, os, select, socket, struct, subprocess, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

E = os.environ.get
ATTRIBUTION = 'iReTune originally created by derkenblosh — https://github.com/derkenblosh/iReTune — Support: https://ko-fi.com/derkenblosh'
SPOTIFY_NAME = E('SPOTIFY_NAME', 'Onkyo TX-NR801')
NTSP_NAME = E('NTSP_NAME', socket.gethostname())[:63]
NTSP_ENABLE = E('NTSP_ENABLE', '1') == '1'
PORT_CMND = int(E('NTSP_CMND_PORT', '60096'))
PORT_PUSH = int(E('NTSP_PUSH_PORT', '60097'))
DISCOVERY = E('NTSP_DISCOVERY', '1') == '1'
STATUS_PORT = int(E('STATUS_PORT', '8097'))
STATUS_BIND = E('STATUS_BIND', '0.0.0.0')           # unauthenticated control API: keep it on your LAN only
PREBUF = float(E('PREBUF_SEC', '2.0'))
PLAY_ON_LOGIN = E('PLAY_ON_LOGIN', 'auto')          # auto | always | never
BITRATE = E('MP3_BITRATE', '320k')
VERBOSE = E('NTSP_VERBOSE', '0') == '1'
VER = 0x0002073B
SONG_ID = 1
FILE_SIZE = 2_000_000_000                           # ~13.9 h at 40 KB/s; re-based on every select
TAIL = 256 * 1024                                   # reads this close to "EOF" are tag probes -> zeros
RATE = 44100 * 4                                    # S16LE stereo bytes/s

def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)

def hx(b, n=48):
    return b[:n].hex(' ') + (' ..(+%d)' % (len(b) - n) if len(b) > n else '')

# ---------------------------------------------------------------- MP3 ring buffer
class Ring:
    def __init__(self, cap=8 * 1024 * 1024):
        self.cap = cap; self.buf = bytearray(); self.start = 0; self.cv = threading.Condition()
    @property
    def end(self):
        return self.start + len(self.buf)
    def append(self, data):
        with self.cv:
            self.buf += data
            if len(self.buf) > self.cap:
                drop = len(self.buf) - self.cap; del self.buf[:drop]; self.start += drop
            self.cv.notify_all()
    def read(self, pos, size, timeout=8.0):
        deadline = time.time() + timeout
        with self.cv:
            while self.end < pos + size and time.time() < deadline:
                self.cv.wait(0.2)
            if pos < self.start:
                log('ring: reader fell behind by %d bytes; skipping ahead' % (self.start - pos)); pos = self.start
            return bytes(self.buf[pos - self.start: pos - self.start + size])
    def frame_aligned(self, pos):
        # first MPEG-1 Layer III frame header at/after pos (FF FB/FA, 320 kbps idx 14), confirmed by the next header
        with self.cv:
            b = self.buf; i = max(0, pos - self.start)
            while i + 1500 < len(b):
                if b[i] == 0xFF and (b[i + 1] & 0xFE) == 0xFA and (b[i + 2] >> 4) == 0xE and ((b[i + 2] >> 2) & 3) == 0:
                    n = 144 * 320000 // 44100 + ((b[i + 2] >> 1) & 1)
                    if b[i + n] == 0xFF and (b[i + n + 1] & 0xFE) == 0xFA:
                        return self.start + i
                i += 1
            return pos

RING = Ring()

# ---------------------------------------------------------------- audio pipeline
SOLOIST_URL = E('SOLOIST_URL', 'https://soloist-builds.spotifycdn.com/soloist_release_x86_64.tar.gz')
SOLOIST_BIN = '/data/bin/soloist'
SOLOIST_DATA = E('SOLOIST_DATA_DIR', '/data/soloist')
SOLOIST_CACHE = E('SOLOIST_CACHE_DIR', '/cache')
WS_PORT = int(E('SOLOIST_WS_PORT', '57100'))
MAX_AGE = float(E('SOLOIST_MAX_AGE_DAYS', '75'))

def soloist_version():
    try:
        return subprocess.run([SOLOIST_BIN, '--version'], capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception as e:
        return ''

def soloist_build_age_days(ver):
    import re, datetime
    m = re.search(r'\((20\d{6})\)', ver or '')
    if not m: return None
    d = datetime.datetime.strptime(m.group(1), '%Y%m%d')
    return (datetime.datetime.now() - d).total_seconds() / 86400

def soloist_download(why):
    """Fetch the official Soloist build (never redistributed/committed) into /data/bin."""
    import tarfile, urllib.request, io
    log('soloist: downloading official build (%s) from %s' % (why, SOLOIST_URL))
    try:
        raw = urllib.request.urlopen(SOLOIST_URL, timeout=120).read()
        with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as tf:
            m = next(x for x in tf.getmembers() if x.isfile() and os.path.basename(x.name) == 'soloist')
            data = tf.extractfile(m).read()
        os.makedirs(os.path.dirname(SOLOIST_BIN), exist_ok=True)
        tmp = SOLOIST_BIN + '.new'
        with open(tmp, 'wb') as f: f.write(data)
        os.chmod(tmp, 0o755); os.replace(tmp, SOLOIST_BIN)
        log('soloist: installed', soloist_version()); return True
    except Exception as e:
        log('soloist: download failed', repr(e)); return False

def soloist_ensure(force=False):
    ver = soloist_version() if os.path.exists(SOLOIST_BIN) else ''
    age = soloist_build_age_days(ver)
    if force or not ver or age is None or age > MAX_AGE:
        soloist_download('forced' if force else 'missing' if not ver else 'build age %.0f d' % (age or -1))
        ver = soloist_version(); age = soloist_build_age_days(ver)
    log('soloist: %s (build age %s d, expires at 90 d)' % (ver, None if age is None else round(age)))
    return ver, age

def peak(chunk):
    if len(chunk) < 4: return 0
    mv = memoryview(chunk[:len(chunk) // 2 * 2]).cast('h')[::31]
    return max(max(mv), -min(mv)) if len(mv) else 0

class Audio:
    def __init__(self):
        self.state = 'idle'; self.meta = {}; self.last_pcm = 0.0; self.proc = None; self.ff = None; self.rec = None
        self.bytes_in = 0; self.bytes_raw = 0; self.bytes_out = 0; self.peak = 0
        self.ws_ok = False; self.logged_in = False; self.active = False; self.volume = None
        self.soloist_ver = ''; self.soloist_age = None; self.restart = False
    def start(self):
        self.ff = subprocess.Popen(
            ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 's16le', '-ar', '44100', '-ac', '2', '-i', 'pipe:0',
             '-c:a', 'libmp3lame', '-b:a', BITRATE, '-reservoir', '0', '-write_xing', '0', '-id3v2_version', '0',
             '-flush_packets', '1', '-f', 'mp3', 'pipe:1'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        threading.Thread(target=self.mp3_reader, daemon=True).start()
        threading.Thread(target=self.parec_loop, daemon=True).start()
        threading.Thread(target=self.soloist_loop, daemon=True).start()
        threading.Thread(target=self.pacer, daemon=True).start()
        threading.Thread(target=ws_loop, daemon=True).start()
        threading.Thread(target=self.update_watch, daemon=True).start()
    def soloist_loop(self):
        os.makedirs(SOLOIST_DATA, exist_ok=True); os.makedirs(SOLOIST_CACHE, exist_ok=True)
        force = False
        while True:
            self.soloist_ver, self.soloist_age = soloist_ensure(force); force = False
            key = E('SOLOIST_API_KEY', '')
            cmd = [SOLOIST_BIN, '--device-name', SPOTIFY_NAME, '--data-dir', SOLOIST_DATA, '--cache-dir', SOLOIST_CACHE,
                   '--ws', '127.0.0.1:%d' % WS_PORT, '--initial-volume', E('INITIAL_VOLUME', '100')]
            if E('SOLOIST_EXTRA'): cmd += E('SOLOIST_EXTRA').split()
            log('starting', ' '.join(cmd), '--api-key <SOLOIST_API_KEY>' if key else '(no api key in env!)')
            if key: cmd += ['--api-key', key]
            self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, env=dict(os.environ, PULSE_SINK='onkyo'))
            rc = self.proc.wait(); self.ws_ok = False
            if rc == 10:
                log('soloist exited rc=10 (build expired) -> downloading a new build'); force = True
            elif self.restart:
                log('soloist restarted for update'); self.restart = False
            else:
                log('soloist exited rc=%s; restarting in 5 s' % rc); time.sleep(5)
    def update_watch(self):
        # daily: if the build is older than MAX_AGE, fetch a new one and restart Soloist (only when not playing)
        while True:
            time.sleep(6 * 3600)
            if self.soloist_age is not None and self.soloist_age + 0.25 > MAX_AGE and self.state != 'playing':
                if soloist_download('scheduled, age %.0f d' % self.soloist_age) and self.proc:
                    self.restart = True; self.proc.terminate()
    def update_now(self):
        ok = soloist_download('http /update-soloist')
        if ok and self.proc: self.restart = True; self.proc.terminate()
        return ok
    def parec_loop(self):
        while True:
            self.rec = subprocess.Popen(['parec', '--device=onkyo.monitor', '--format=s16le', '--rate=44100', '--channels=2',
                                         '--raw', '--latency-msec=40'], stdout=subprocess.PIPE, bufsize=0)
            os.set_blocking(self.rec.stdout.fileno(), False)
            log('capturing onkyo.monitor (pid %d)' % self.rec.pid)
            rc = self.rec.wait(); log('parec exited rc=%s; restarting in 2 s' % rc); time.sleep(2)
    def pacer(self):
        # Exactly real-time PCM to the encoder: null-sink monitor data when available, silence otherwise.
        t0 = time.monotonic(); sent = 0; pend = b''
        while True:
            time.sleep(0.01)
            due = int((time.monotonic() - t0) * RATE) // 4 * 4 - sent
            if due <= 0: continue
            if due > RATE:                       # stalled (host hiccup): resync the clock, don't burst
                t0 = time.monotonic(); sent = 0; continue
            chunk = pend
            p = self.rec
            if p and p.stdout and len(chunk) < due:
                try:
                    while len(chunk) < due:
                        d = p.stdout.read(due - len(chunk) + 4096)
                        if not d: break
                        chunk += d
                except (BlockingIOError, ValueError, OSError, TypeError):
                    pass
            if len(chunk) > due + RATE // 2:     # capture running ahead of our clock: drop the excess
                chunk = chunk[-(due + RATE // 4) // 4 * 4:]
            pend = chunk[due:]; chunk = chunk[:due]
            if chunk:
                self.bytes_raw += len(chunk); pk = peak(chunk); self.peak = pk
                if pk > 8:                       # real (non-silent) audio coming out of Soloist
                    self.last_pcm = time.time(); self.bytes_in += len(chunk)
            if len(chunk) < due:
                chunk += b'\0' * (due - len(chunk))
            try:
                self.ff.stdin.write(chunk)
            except BrokenPipeError:
                log('ffmpeg died'); os._exit(1)
            sent += due
    def mp3_reader(self):
        while True:
            d = self.ff.stdout.read(4096)
            if not d:
                log('ffmpeg stdout closed'); os._exit(1)
            self.bytes_out += len(d); RING.append(d)

AUDIO = Audio()

# ---------------------------------------------------------------- NTSP server
def cstr(s, n):
    b = (s or '').encode('latin-1', 'replace')[:n - 1]
    return b + b'\0' * (n - len(b))

def cur_title():
    m = AUDIO.meta
    return (m.get('NAME') or 'Spotify'), (m.get('ARTISTS') or 'Spotify'), (m.get('ALBUM') or getattr(AUDIO, 'context', '') or 'Spotify')

def rec_c4():
    t, a, al = cur_title()
    r = bytearray(0xC4)
    struct.pack_into('<IIIII', r, 0, SONG_ID, 1, 1, 0, 1)
    r[0x14:0x34] = cstr(t, 32); r[0x34:0x54] = cstr(a, 32); r[0x54:0x74] = cstr(al, 32); r[0x74:0x94] = cstr('Spotify', 32)
    struct.pack_into('<IIII', r, 0xB4, 0, 59, 59, 1)
    return bytes(r)

def rec_620():
    t, a, al = cur_title()
    r = bytearray(0x620)
    r[0:0x104] = cstr('/spotify/live.mp3', 0x104)
    r[0x104:0x184] = cstr(t, 0x80); r[0x184:0x204] = cstr(a, 0x80); r[0x204:0x284] = cstr(al, 0x80); r[0x284:0x304] = cstr('Spotify', 0x80)
    struct.pack_into('<IIIIIII', r, 0x604, 3599000, 1, SONG_ID, 1, 1, 1, 1)
    return bytes(r)

def frame(payload, kind, seq):
    return b'NTSP' + struct.pack('<5I', VER, 0x18, len(payload), seq & 0xffffffff, kind) + payload

def recv_exact(s, n):
    b = b''
    while len(b) < n:
        c = s.recv(n - len(b))
        if not c: raise ConnectionError('closed')
        b += c
    return b

def read_frame(s):
    h = recv_exact(s, 24)
    while h[:4] != b'NTSP':
        h = h[1:] + recv_exact(s, 1)
    ver, hl, ln, seq, kind = struct.unpack('<5I', h[4:24])
    return ver, ln, seq, kind, (recv_exact(s, ln) if ln else b'')

class Client:
    def __init__(self):
        self.cmnd = None; self.push = None; self.addr = None; self.lock = threading.Lock()
        self.conn_id = 0; self.selected = False; self.base = 0; self.last_read = 0.0
        self.status = None; self.pushes = {}; self.last_push = 0.0; self.reads = 0
CL = Client()

def send(sock, data, what, quiet=False):
    with CL.lock:
        sock.sendall(data)
    if VERBOSE or not quiet: log('  >>', what, hx(data) if VERBOSE else '')

def streaming():
    return CL.selected and time.time() - CL.last_read < 4

def push_play(why):
    if not CL.push:
        log('play push skipped (%s): receiver not connected' % why); return False
    rec = bytearray(0x210)
    struct.pack_into('<iiiIi', rec, 0, 0, 0, 0, 0x12, SONG_ID)
    struct.pack_into('<i', rec, 0x114, 1)
    CL.pushes[CL.conn_id] = CL.pushes.get(CL.conn_id, 0) + 1; CL.last_push = time.time()
    try:
        send(CL.push, frame(bytes(rec), 0, 0), 'PLAY push id=%d (%s)' % (SONG_ID, why)); return True
    except OSError as e:
        log('play push failed', e); return False

def handle(op, body, seq, sock):
    st0 = struct.pack('<i', 0)
    a = lambda i: struct.unpack_from('<i', body, 4 * i)[0] if len(body) >= 4 * (i + 1) else None
    def reply(payload, what, quiet=False):
        send(sock, frame(payload, 4, seq), what, quiet)
    if op == 0x0a:
        CL.status = a(1)
        log('  receiver status %s (1=playing 2=idle)' % CL.status)
        if CL.status == 2 and AUDIO.state == 'playing':
            threading.Thread(target=idle_play, args=(CL.conn_id,), daemon=True).start()
    if op in (0x0b, 0x0a) and not getattr(CL, 'login_done', None) == CL.conn_id:
        CL.login_done = CL.conn_id
        threading.Thread(target=on_login, args=(CL.conn_id,), daemon=True).start()
    if op == 0x800:
        return reply(st0 + b'http://www.onkyo.net/\0', 'PresURL')
    if op == 0x08:
        return reply(struct.pack('<I', VER), 'Version')
    if op in (0x0e, 0x600, 0x601, 0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x700, 0x42, 0x1000a, 0x10009):
        return reply(st0, 'ok op=%#x' % op, quiet=(op == 0x700))
    if op in (0x03, 0x35, 0x10003, 0x10035, 0x30):
        frm = a(1) or 0
        items = 1 if frm == 0 else 0
        rec = rec_620() if op in (0x35, 0x10035) else rec_c4()
        return reply(struct.pack('<ii', items, 0) + (rec if items else b''), 'list (%s)' % cur_title()[0])
    if op in (0x05, 0x10005):
        t, ar, al = cur_title()
        blk = bytearray(256)
        tag = b'TAG' + cstr(t, 31)[:30] + cstr(ar, 31)[:30] + cstr(al, 31)[:30] + b'2026' + bytes(30) + b'\x0c'
        blk[:len(tag)] = tag
        return reply(struct.pack('<II', 0, FILE_SIZE) + bytes(blk), 'info size=%d' % FILE_SIZE)
    if op in (0x0f, 0x1000f):
        return reply(struct.pack('<ii', 1, 0) + rec_c4(), 'get1')
    if op in (0x04, 0x10004, 0x10007, 0x1000b):
        live = RING.end
        CL.base = RING.frame_aligned(max(RING.start, live - int(PREBUF * 40000)))
        CL.selected = True; CL.reads = 0
        log('  SELECT Spotify: stream base=%d (live-%d B, %.1f s)' % (CL.base, live - CL.base, (live - CL.base) / 40000))
        return reply(st0, 'select ok')
    if op == 0x06 or (op & 0xffff) == 0x06:
        if len(body) >= 20 and op != 0x06:
            off = (a(1) & 0xffffffff) | (a(2) << 32); size = a(3)
        elif len(body) >= 20:
            off = struct.unpack_from('<Q', body, 4)[0]; size = struct.unpack_from('<I', body, 12)[0]
        else:
            off, size = a(1) & 0xffffffff, a(2)
        size = max(0, min(size, 65536))
        if not CL.selected:
            return reply(struct.pack('<i', -3), 'read: nothing selected')
        CL.last_read = time.time(); CL.reads += 1
        if off >= FILE_SIZE - TAIL:
            data = bytes(min(size, max(0, FILE_SIZE - off)))     # tail/ID3v1 probe -> zeros, no tag
            what = 'tail probe off=%d size=%d' % (off, size)
        else:
            data = RING.read(CL.base + off, size)
            what = 'read off=%d size=%d -> %d (lag %.1f s)' % (off, size, len(data), (RING.end - CL.base - off) / 40000)
        send(sock, frame(st0 + data, 4, seq), what, quiet=CL.reads > 8 and CL.reads % 500)
        return
    if op == 0x01:
        CL.selected = False
        return reply(st0, 'close')
    if op == 0x07:
        return reply(bytes(0x210), 'event none', quiet=True)
    if op == 0x10000:
        return reply(st0 + struct.pack('<I', int(time.time())), 'time')
    if 0x300 <= op <= 0x3ff:
        log('  firmware opcode %#x refused' % op)
        return reply(struct.pack('<i', -1), 'fw refuse')
    log('  unknown op %#x -> status 0' % op)
    return reply(st0, 'unknown ok')

def on_login(conn):
    time.sleep(3)
    if conn != CL.conn_id: return
    if PLAY_ON_LOGIN == 'always' or (PLAY_ON_LOGIN == 'auto' and AUDIO.state == 'playing'):
        push_play('receiver login')
    else:
        log('receiver logged in; Spotify %s -> waiting for playback to start' % AUDIO.state)

def idle_play(conn):
    time.sleep(4)
    if conn != CL.conn_id or streaming() or AUDIO.state != 'playing': return
    if CL.pushes.get(conn, 0) >= 3: return
    push_play('receiver idle while Spotify playing')

def cmnd_loop(s, addr):
    CL.conn_id += 1; CL.cmnd = s; CL.addr = addr; CL.selected = False
    log('CMND connect', addr, 'conn', CL.conn_id)
    try:
        while True:
            ver, ln, seq, kind, body = read_frame(s)
            op = struct.unpack_from('<I', body)[0] if len(body) >= 4 else None
            if VERBOSE or op not in (0x06, 0x700): log('<< CMND op=%s len=%d %s' % (hex(op) if op is not None else None, ln, hx(body)))
            if op is None: continue
            try: handle(op, body, seq, s)
            except Exception as e: log('  handler error', repr(e))
    except Exception as e:
        log('CMND closed', addr, repr(e))
    if CL.cmnd is s: CL.cmnd = None; CL.selected = False

def push_loop(s, addr):
    log('PUSH connect', addr); CL.push = s
    try:
        while True:
            ver, ln, seq, kind, body = read_frame(s)
            op = struct.unpack_from('<I', body)[0] if len(body) >= 4 else None
            log('<< PUSH op=%s kind=%d %s' % (hex(op) if op is not None else None, kind, hx(body)))
            if kind == 5 and op is not None:
                try: handle(op, body, seq, s)
                except Exception as e: log('  handler error', repr(e))
    except Exception as e:
        log('PUSH closed', addr, repr(e))
    if CL.push is s: CL.push = None

def listener(port, fn):
    ls = socket.socket(); ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ls.bind(('0.0.0.0', port)); ls.listen(5)
    log('NTSP listening tcp', port)
    while True:
        c, a = ls.accept()
        c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        threading.Thread(target=fn, args=(c, a), daemon=True).start()

def mac_bytes():
    return bytes.fromhex(E('NTSP_MAC', '00:50:56:C0:00:08').replace(':', '').replace('-', ''))

def discovery():
    us = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    us.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    us.bind(('0.0.0.0', PORT_CMND))
    pkt = bytearray(128)
    pkt[0:4] = b'NTSP'; pkt[4:4 + len(NTSP_NAME)] = NTSP_NAME.encode()
    struct.pack_into('<IIHHI', pkt, 0x44, 0x10, 3, 1, PORT_PUSH, 0x20F)
    pkt[0x54:0x5A] = mac_bytes()
    log('NTSP discovery on udp', PORT_CMND, 'as', NTSP_NAME)
    n = 0
    while True:
        d, a = us.recvfrom(2048)
        if d[:4] == b'NTSP':
            us.sendto(bytes(pkt), a); n += 1
            if n < 6 or n % 50 == 0: log('discovery from', a, '-> replied #%d' % n)

def keepalive():
    while True:
        time.sleep(60)
        if CL.push:
            try: send(CL.push, frame(b'', 3, 0xffffffff), 'ping', quiet=True)
            except OSError as e: log('ping failed', e)

# ---------------------------------------------------------------- Soloist WebSocket events
def ent_meta(item):
    d = (item or {}).get('decorations') or {}
    name = (d.get('identity') or {}).get('name', '')
    # Soloist entity envelope: creators[] = [{"entity": {"decorations": {"identity": {"name": ...}}}}]
    arts = ', '.join(n for n in ((((c.get('entity') or c).get('decorations') or {}).get('identity') or {}).get('name', '')
                                 for c in d.get('creators') or []) if n)
    alb = ((((d.get('parent') or {}).get('entity') or {}).get('decorations') or {}).get('identity') or {}).get('name', '')
    return {'NAME': name, 'ARTISTS': arts, 'ALBUM': alb, 'URI': (item or {}).get('uri', '')}

def ctx_name(ctx):
    return (((ctx or {}).get('decorations') or {}).get('identity') or {}).get('name', '')

RESUME_FILE = E('RESUME_FILE', '/data/resume.json')
def _load_resume():
    try:
        r = json.load(open(RESUME_FILE)); return r if time.time() - r.get('t', 0) < float(E('RESUME_MAX_AGE', '300')) else {}
    except Exception: return {}
RESUME = _load_resume()          # state before the last restart: resume Spotify if it was playing (bridge updates)

def activate_play(why):
    """Soloist comes back inactive + paused after a restart: make it the active device, then play."""
    out = []
    for c in ('activate', 'play'):
        try:
            r = subprocess.run([SOLOIST_BIN, 'ctl', '-w', '127.0.0.1:%d' % WS_PORT, c], capture_output=True, text=True, timeout=15)
            out.append('%s rc=%d' % (c, r.returncode))
        except Exception as e:
            out.append('%s err=%r' % (c, e))
        time.sleep(1.0)
    if 'play rc=0' not in out: out.append('ws play sent=%s' % ws_send({'type': 'command', 'command': 'play'}))
    log('activate+play (%s): %s' % (why, ', '.join(out))); return out

def set_status(st):
    old = AUDIO.state; AUDIO.state = st
    if st != old:
        try: json.dump({'state': st, 't': time.time()}, open(RESUME_FILE, 'w'))
        except Exception: pass
    if RESUME.get('state') == 'playing' and st == 'paused' and AUDIO.logged_in:
        RESUME.clear(); threading.Timer(1.0, activate_play, args=('resume after bridge restart',)).start()
    elif st == 'playing': RESUME.clear()
    if st != old: log('spotify status: %s -> %s | %s - %s' % (old, st, AUDIO.meta.get('NAME', ''), AUDIO.meta.get('ARTISTS', '')))
    if st == 'playing' and old != 'playing' and NTSP_ENABLE and not streaming() and time.time() - CL.last_push > 5:
        threading.Timer(0.5, lambda: (not streaming()) and push_play('spotify playing')).start()

def on_ws_event(m):
    t = m.get('type')
    if t == 'auth_state':
        AUDIO.logged_in = bool(m.get('logged_in')); AUDIO.active = bool(m.get('is_active'))
        log('soloist auth_state: logged_in=%s active=%s' % (AUDIO.logged_in, AUDIO.active))
        if RESUME.get('state') == 'playing' and AUDIO.logged_in and AUDIO.state != 'playing':
            RESUME.clear(); threading.Timer(3.0, activate_play, args=('resume after bridge restart (login)',)).start()
    elif t == 'playback_state':
        if m.get('item'): AUDIO.meta = ent_meta(m['item'])
        if 'context' in m: AUDIO.context = ctx_name(m.get('context'))
        if m.get('volume') is not None: AUDIO.volume = m['volume']
        AUDIO.active = bool(m.get('is_active', AUDIO.active))
        set_status(m.get('status') or 'idle')
    elif t == 'track_changed':
        AUDIO.meta = ent_meta(m.get('item'))
        log('spotify track: %s - %s [%s]' % (AUDIO.meta['NAME'], AUDIO.meta['ARTISTS'], AUDIO.meta['ALBUM']))
    elif t == 'playback_changed':
        set_status(m.get('status') or 'idle')
    elif t == 'context_changed':
        AUDIO.context = ctx_name(m.get('context')); log('spotify context: %r' % AUDIO.context)
    elif t == 'volume_changed':
        AUDIO.volume = m.get('volume')
    elif t == 'device_changed':
        AUDIO.active = bool(m.get('is_active')); log('soloist device_changed: active=%s' % AUDIO.active)
        if not AUDIO.active and AUDIO.state == 'playing': set_status('paused')
    elif t == 'error':
        log('soloist ws error:', m.get('message'))

def ws_send(obj):
    w = getattr(AUDIO, 'ws', None)
    if not w: return False
    try: w.send(json.dumps(obj)); return True
    except Exception as e: log('ws send failed', repr(e)); return False

def ws_loop():
    from websockets.sync.client import connect
    while True:
        try:
            with connect('ws://127.0.0.1:%d' % WS_PORT, open_timeout=5, max_size=None) as w:
                AUDIO.ws = w; AUDIO.ws_ok = True; log('soloist ws connected')
                for raw in w:
                    try: m = json.loads(raw)
                    except Exception: continue
                    if VERBOSE: log('ws <<', str(raw)[:300])
                    try: on_ws_event(m)
                    except Exception as e: log('ws event error', repr(e))
        except Exception as e:
            if AUDIO.ws_ok: log('soloist ws closed', repr(e))
        AUDIO.ws = None; AUDIO.ws_ok = False; time.sleep(2)

# ---------------------------------------------------------------- status / control (LAN)
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _j(self, o, code=200):
        b = json.dumps(o, indent=1).encode(); self.send_response(code)
        self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if self.path.split('?', 1)[0] in ('/', '/about', '/legal'):
            body = (ATTRIBUTION + '\nLicensed under GPL-3.0. See LICENSE and ADDITIONAL-TERMS.md.\n').encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers(); self.wfile.write(body); return
        if self.path.startswith('/play') and not self.path.startswith('/play_spotify'):
            return self._j({'pushed': push_play('http /play')})
        if self.path.startswith('/activate_play'):
            return self._j({'result': activate_play('http /activate_play')})
        if self.path.startswith('/update-soloist'):
            return self._j({'downloaded': AUDIO.update_now()})
        for c in ('pause', 'play_spotify', 'skip_next', 'skip_prev'):
            if self.path.startswith('/' + c):
                return self._j({'sent': ws_send({'type': 'command', 'command': 'play' if c == 'play_spotify' else c})})
        if self.path.startswith('/stream.mp3'):       # debug tap of the live MP3 (e.g. VLC)
            self.send_response(200); self.send_header('Content-Type', 'audio/mpeg'); self.end_headers()
            pos = RING.frame_aligned(max(RING.start, RING.end - 40000))
            try:
                while True:
                    d = RING.read(pos, 8192, timeout=2)
                    if d: self.wfile.write(d); pos += len(d)
            except OSError: return
        t, ar, al = cur_title()
        self._j({'spotify': {'state': AUDIO.state, 'title': t, 'artist': ar, 'album': al, 'uri': AUDIO.meta.get('URI', ''),
                             'context': getattr(AUDIO, 'context', ''), 'pcm_bytes': AUDIO.bytes_in,
                             'capture_bytes': AUDIO.bytes_raw, 'peak': AUDIO.peak,
                             'last_pcm_age_s': round(time.time() - AUDIO.last_pcm, 1) if AUDIO.last_pcm else None},
                 'soloist': {'version': AUDIO.soloist_ver, 'build_age_days': None if AUDIO.soloist_age is None else round(AUDIO.soloist_age, 1),
                             'ws': AUDIO.ws_ok, 'logged_in': AUDIO.logged_in, 'active': AUDIO.active, 'volume': AUDIO.volume},
                 'attribution': ATTRIBUTION,
                 'encoder': {'mp3_bytes': AUDIO.bytes_out, 'ring_start': RING.start, 'ring_end': RING.end},
                 'receiver': {'ntsp_enabled': NTSP_ENABLE, 'connected': bool(CL.cmnd), 'push': bool(CL.push),
                              'addr': CL.addr and CL.addr[0], 'status': CL.status, 'streaming': streaming(),
                              'reads': CL.reads, 'lag_s': round((RING.end - CL.base) / 40000, 1) if CL.selected else None}})

def main():
    log('iretune-bridge starting: spotify name %r, ntsp %s (cmnd %d push %d discovery %s)' % (SPOTIFY_NAME, NTSP_ENABLE, PORT_CMND, PORT_PUSH, DISCOVERY))
    log(ATTRIBUTION)
    AUDIO.start()
    if NTSP_ENABLE:
        threading.Thread(target=listener, args=(PORT_CMND, cmnd_loop), daemon=True).start()
        threading.Thread(target=listener, args=(PORT_PUSH, push_loop), daemon=True).start()
        threading.Thread(target=keepalive, daemon=True).start()
        if DISCOVERY: threading.Thread(target=discovery, daemon=True).start()
    ThreadingHTTPServer((STATUS_BIND, STATUS_PORT), H).serve_forever()

if __name__ == '__main__':
    main()

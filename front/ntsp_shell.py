#!/usr/bin/env python3
# iReTune originally created by derkenblosh — https://github.com/derkenblosh/iReTune — Support: https://ko-fi.com/derkenblosh
# Additional terms under GPL-3.0 Section 7(b): preserve the attribution line above, unmodified,
# in source headers, the README, and any Appropriate Legal Notices. See ADDITIONAL-TERMS.md.
"""ntsp_shell.py - minimal, long-lived NTSP front shell for the Onkyo TX-NR801 (runs on a PC on the receiver's LAN).

The SHELL owns everything that must survive logic updates: the UDP discovery socket, TCP listeners, the receiver's
CMND/PUSH sockets and session state, the 60 s keepalive, the backend MP3 stream + silence filler + ring buffer, and
the metadata poll. All protocol behaviour (list/info/select/read replies, play pushes, track-change/pause refresh,
display text, /srq) lives in ntsp_logic.py, which is hot-reloaded on GET /reload or when its mtime changes.
A reload compiles + loads the new file under a fresh module name, runs its selftest() against fake sockets, and only
then swaps it in; on any failure the old module stays active. Sockets are never closed by a reload.

Change THIS file only when unavoidable: restarting the shell drops the receiver session (= AC unplug).
Env (all optional except BACKEND; put them in front/.env, see .env.example; real environment variables win):
     BACKEND http://<bridge-host>:8097  FRONT_CMND 60096  FRONT_PUSH 60097  FRONT_UDP 1
     FRONT_NAME <this PC's hostname>  FRONT_MAC 005056C00008  FRONT_STATUS_PORT 8099 (127.0.0.1)
     FRONT_LOG <dir>/ntsp_front.log  FRONT_LOGIC <dir>/ntsp_logic.py   (logic env vars: see ntsp_logic.py)
FRONT_MAC is only echoed in the discovery reply (like the original Net-Tune server did); the default is the fixed MAC
VMware Workstation gives its VMnet8 adapter, which is what the server we captured reported. Any 6 bytes work so far.
"""
import importlib.util, json, os, socket, struct, threading, time, traceback, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

E = os.environ.get
HERE = os.path.dirname(os.path.abspath(__file__))
ATTRIBUTION = 'iReTune originally created by derkenblosh — https://github.com/derkenblosh/iReTune — Support: https://ko-fi.com/derkenblosh'

def _load_dotenv(path):
    """Minimal .env reader: KEY=VALUE lines, # comments, optional quotes. Existing environment variables win."""
    try: lines = open(path, encoding='utf-8-sig').read().splitlines()
    except OSError: return
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith('#') or '=' not in ln: continue
        k, v = ln.split('=', 1); k = k.strip(); v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in '"\'': v = v[1:-1]
        elif ' #' in v: v = v.split(' #', 1)[0].rstrip()
        if k: os.environ.setdefault(k, v)
_load_dotenv(os.environ.get('FRONT_ENV', os.path.join(HERE, '.env')))
P_CMND = int(E('FRONT_CMND', '60096')); P_PUSH = int(E('FRONT_PUSH', '60097'))
UDP_ON = E('FRONT_UDP', '1') == '1'
NAME = E('FRONT_NAME', socket.gethostname()).encode()[:63]
MAC = bytes.fromhex(E('FRONT_MAC', '005056C00008'))
BACKEND = E('BACKEND', 'http://127.0.0.1:8097').rstrip('/')   # the iReTune bridge status/stream port
ST_PORT = int(E('FRONT_STATUS_PORT', '8099'))
LOGF = E('FRONT_LOG', os.path.join(HERE, 'ntsp_front.log'))
LOGIC_PATH = E('FRONT_LOGIC', os.path.join(HERE, 'ntsp_logic.py'))
VER = 0x0002073B; BPS = 40000
SHELL_VERSION = 'shell-1'

_ll = threading.Lock()
def log(*a):
    line = time.strftime('%H:%M:%S') + ' ' + ' '.join(str(x) for x in a)
    with _ll:
        try:
            if os.path.exists(LOGF) and os.path.getsize(LOGF) > 20_000_000: os.replace(LOGF, LOGF + '.1')
            with open(LOGF, 'a', encoding='utf-8') as f: f.write(line + '\n')
        except Exception: pass
    try: print(line, flush=True)
    except Exception: pass

# ---------------------------------------------------------------- MP3 frames + ring
BR = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]; SR = [44100, 48000, 32000, 0]
def frame_len(b, i):
    if b[i] != 0xFF or (b[i + 1] & 0xFE) != 0xFA: return 0
    br = BR[b[i + 2] >> 4]; sr = SR[(b[i + 2] >> 2) & 3]
    if not br or not sr: return 0
    return 144000 * br // sr + ((b[i + 2] >> 1) & 1)

def split_frames(acc):
    out = []; i = 0; n = len(acc)
    while i + 4 <= n:
        L = frame_len(acc, i)
        if not L: i += 1; continue
        if i + L > n: break
        if i + L + 2 <= n and frame_len(acc, i + L) == 0: i += 1; continue
        out.append(bytes(acc[i:i + L])); i += L
    return out, acc[i:]

def load_silence():
    try:
        fr, _ = split_frames(bytearray(open(os.path.join(HERE, 'silence.mp3'), 'rb').read()))
        fr = fr[4:-4] or fr
        if fr: return fr
    except Exception as e: log('silence.mp3 missing', repr(e))
    return [b'\xff\xfb\xe0\x64' + bytes(1040), b'\xff\xfb\xe2\x64' + bytes(1041)]
SILENCE = load_silence()

class Ring:
    def __init__(self, cap=8 * 1024 * 1024):
        self.cap = cap; self.buf = bytearray(); self.start = 0; self.cv = threading.Condition(); self.starts = []
    @property
    def end(self): return self.start + len(self.buf)
    def add_frames(self, frames):
        with self.cv:
            for f in frames: self.starts.append(self.end); self.buf += f
            if len(self.buf) > self.cap:
                drop = len(self.buf) - self.cap; del self.buf[:drop]; self.start += drop
                k = 0
                while k < len(self.starts) and self.starts[k] < self.start: k += 1
                del self.starts[:k]
            self.cv.notify_all()
    def aligned(self, pos):
        with self.cv:
            for s in self.starts:
                if s >= pos: return s
            return self.end
    def read(self, pos, size, timeout=6.0):
        deadline = time.time() + timeout
        with self.cv:
            while self.end < pos + size and time.time() < deadline: self.cv.wait(0.2)
            if pos < self.start: log('ring: reader behind by %d B; skipping ahead' % (self.start - pos)); pos = self.start
            return bytes(self.buf[pos - self.start: pos - self.start + size])

# ---------------------------------------------------------------- shared state handed to the logic module
class NS:
    def __init__(self, **k): self.__dict__.update(k)

RING = Ring()
SRC = NS(real_bytes=0, sil_frames=0, connected=False, last_data=0.0, reconnects=0)
META = NS(state='unknown', title='', artist='', album='', context='', uri='', ok=False, at=0.0, raw={},
          track_key=None, mark=None, changed_at=0.0, ever_ok=False, last_ok_state=None, down_since=None)
CL = NS(cmnd=None, push=None, addr=None, conn_id=0, selected=False, base=0, last_read=0.0, status=None, reads=0,
        last_push=0.0, pushes=0, unanswered=0, login_done=None, use_mark=False, sessions=0, lock=threading.Lock())
STORE = {}                                   # logic module's persistent scratch space (survives reloads)
FILL = threading.Lock()

def frame(payload, kind, seq): return b'NTSP' + struct.pack('<5I', VER, 0x18, len(payload), seq & 0xffffffff, kind) + payload
def send(sock, data, what, quiet=False):
    with CL.lock: sock.sendall(data)
    if not quiet: log('  >>', what)
def http_get(path, timeout=3): return urllib.request.urlopen(BACKEND + path, timeout=timeout).read()

S = NS(log=log, RING=RING, SRC=SRC, META=META, CL=CL, STORE=STORE, frame=frame, send=send, http_get=http_get,
       BPS=BPS, VER=VER, BACKEND=BACKEND, E=E, HERE=HERE, time=time, struct=struct, threading=threading)

# ---------------------------------------------------------------- logic module + hot reload
LOGIC = None; LOGIC_MTIME = 0.0; LOGIC_GEN = 0; _rl = threading.Lock(); LAST_RELOAD = {}

def _load(path):
    global LOGIC_GEN
    src = open(path, encoding='utf-8').read()
    compile(src, path, 'exec')                                    # syntax check before executing anything
    LOGIC_GEN += 1
    spec = importlib.util.spec_from_file_location('ntsp_logic_g%d' % LOGIC_GEN, path)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    for fn in ('handle', 'on_login', 'on_status', 'tick', 'http', 'selftest'):
        if not callable(getattr(mod, fn, None)): raise RuntimeError('logic module lacks %s()' % fn)
    mod.selftest(S)                                               # must not touch real sockets / receiver state
    return mod

def reload_logic(why):
    global LOGIC, LOGIC_MTIME
    with _rl:
        try: mt = os.path.getmtime(LOGIC_PATH)
        except OSError as e: LAST_RELOAD.update(ok=False, why=why, err=repr(e)); return False
        try:
            mod = _load(LOGIC_PATH)
        except Exception as e:
            LOGIC_MTIME = mt                                      # don't retry the same broken file every 2 s
            err = ''.join(traceback.format_exception_only(type(e), e)).strip()
            log('logic reload REJECTED (%s): %s -> keeping %s' % (why, err, getattr(LOGIC, 'VERSION', None)))
            LAST_RELOAD.update(ok=False, why=why, err=err, at=time.strftime('%H:%M:%S')); return False
        old = LOGIC; LOGIC = mod; LOGIC_MTIME = mt
        try:
            if hasattr(mod, 'activated'): mod.activated(S, old)
        except Exception as e: log('logic activated() error', repr(e))
        log('logic loaded (%s): %s' % (why, getattr(mod, 'VERSION', '?')))
        LAST_RELOAD.update(ok=True, why=why, err=None, version=getattr(mod, 'VERSION', '?'), at=time.strftime('%H:%M:%S'))
        return True

def logic_watch():
    while True:
        time.sleep(2)
        try:
            if os.path.getmtime(LOGIC_PATH) != LOGIC_MTIME: reload_logic('mtime change')
        except OSError: pass

def L(fn, *a, default=None):  # noqa: E302
    """Call a logic hook; a logic exception never kills shell threads or sockets."""
    m = LOGIC
    try: return getattr(m, fn)(S, *a)
    except Exception as e:
        log('  logic %s() error: %r' % (fn, e)); return default

S.call = L                                   # logic threads call hooks of the CURRENT module through this

# ---------------------------------------------------------------- backend stream, silence, metadata poll
def backend_stream():
    first = True
    while True:
        try:
            r = urllib.request.urlopen(BACKEND + '/stream.mp3', timeout=5)
            SRC.connected = True; SRC.reconnects += 0 if first else 1
            log('backend stream connected' + ('' if first else ' (reconnect)'))
            skip = 0 if first else 40000; first = False; acc = bytearray()
            while True:
                d = r.read(4096)
                if not d: raise ConnectionError('eof')
                if skip:
                    k = min(skip, len(d)); skip -= k; d = d[k:]
                    if not d: continue
                acc += d
                frames, acc = split_frames(acc)
                if frames:
                    with FILL: RING.add_frames(frames); SRC.last_data = time.time()
                    SRC.real_bytes += sum(len(f) for f in frames)
        except Exception as e:
            if SRC.connected: log('backend stream lost:', repr(e))
            SRC.connected = False; time.sleep(1)

def silence_filler():
    fps = 44100 / 1152; t0 = None; n = 0; k = 0
    while True:
        time.sleep(0.05)
        if time.time() - SRC.last_data < 0.6: t0 = None; continue
        if t0 is None: t0 = time.time(); n = 0; log('backend silent -> filling with MP3 silence')
        due = int((time.time() - t0) * fps) + 1 - n
        if due > 0:
            fr = [SILENCE[(k + j) % len(SILENCE)] for j in range(due)]; k += due; n += due
            with FILL:
                if time.time() - SRC.last_data >= 0.6: RING.add_frames(fr); SRC.sil_frames += due

def meta_loop():
    while True:
        try:
            j = json.loads(http_get('/status', 3))
            L('on_status', j)
        except Exception as e:
            if META.ok: log('backend status lost:', repr(e)); META.down_since = time.time()
            META.ok = False
        time.sleep(1)

def tick_loop():
    while True:
        time.sleep(0.2); L('tick')

# ---------------------------------------------------------------- NTSP sockets
def recv_exact(s, n):
    b = b''
    while len(b) < n:
        c = s.recv(n - len(b))
        if not c: raise ConnectionError('closed')
        b += c
    return b
def read_frame(s):
    h = recv_exact(s, 24)
    while h[:4] != b'NTSP': h = h[1:] + recv_exact(s, 1)
    ver, hl, ln, seq, kind = struct.unpack('<5I', h[4:24])
    return ver, ln, seq, kind, (recv_exact(s, ln) if ln else b'')
def hx(b, n=40): return b[:n].hex(' ') + (' ..(+%d)' % (len(b) - n) if len(b) > n else '')

def dispatch(op, body, seq, sock):
    if 0x300 <= op <= 0x3ff:                                      # firmware ops: refused here, whatever the logic says
        log('  firmware opcode %#x refused' % op); return send(sock, frame(struct.pack('<i', -1), 4, seq), 'fw refuse')
    if L('handle', op, body, seq, sock, default='ERR') == 'ERR':  # logic crashed: never leave the receiver hanging
        send(sock, frame(struct.pack('<i', 0), 4, seq), 'fallback ok op=%#x' % op)

def cmnd_loop(s, addr):
    CL.conn_id += 1; CL.cmnd = s; CL.addr = addr; CL.selected = False; CL.unanswered = 0; CL.sessions += 1
    log('CMND connect', addr, 'conn', CL.conn_id)
    try:
        while True:
            ver, ln, seq, kind, body = read_frame(s)
            op = struct.unpack_from('<I', body)[0] if len(body) >= 4 else None
            if op not in (0x06, 0x700): log('<< CMND op=%s len=%d %s' % (hex(op) if op is not None else None, ln, hx(body)))
            if op is not None: dispatch(op, body, seq, s)
    except Exception as e: log('CMND closed', addr, repr(e))
    if CL.cmnd is s: CL.cmnd = None; CL.selected = False

def push_loop(s, addr):
    log('PUSH connect', addr); CL.push = s
    try:
        while True:
            ver, ln, seq, kind, body = read_frame(s)
            op = struct.unpack_from('<I', body)[0] if len(body) >= 4 else None
            log('<< PUSH op=%s kind=%d %s' % (hex(op) if op is not None else None, kind, hx(body)))
            if kind == 5 and op is not None: dispatch(op, body, seq, s)
    except Exception as e: log('PUSH closed', addr, repr(e))
    if CL.push is s: CL.push = None

def listener(port, fn):
    ls = socket.socket(); ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    ls.bind(('0.0.0.0', port)); ls.listen(5); log('NTSP listening tcp', port)
    while True:
        c, a = ls.accept(); c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        threading.Thread(target=fn, args=(c, a), daemon=True).start()

def discovery():
    pkt = bytearray(128); pkt[0:4] = b'NTSP'; pkt[4:4 + len(NAME)] = NAME
    struct.pack_into('<IIHHI', pkt, 0x44, 0x10, 3, 1, P_PUSH, 0x20F); pkt[0x54:0x5A] = MAC
    us = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); us.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    us.bind(('0.0.0.0', P_CMND)); log('discovery on udp %d as %s' % (P_CMND, NAME.decode()))
    n = 0; local = set(); lt = 0.0; last = {}
    while True:
        try: d, a = us.recvfrom(2048)
        except OSError: time.sleep(0.1); continue                 # Windows: ICMP port-unreachable -> WSAECONNRESET
        # Only an exact 4-byte "NTSP" probe is a discovery request. Our 128-byte reply also starts with NTSP:
        # answering it (via another local adapter, e.g. ICS 192.168.137.1) caused a runaway self-reply loop.
        if d != b'NTSP': continue
        now = time.time()
        if now - lt > 30:
            lt = now
            try: local = {x[4][0] for x in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)} | {'127.0.0.1'}
            except Exception: pass
        if a[0] in local or a[0].startswith(('192.168.137.', '169.254.')): continue
        if now - last.get(a, 0) < 0.05: continue
        last[a] = now
        if len(last) > 64: last.clear()
        us.sendto(bytes(pkt), a); n += 1
        if n <= 5 or n % 50 == 0: log('discovery from %s -> replied #%d' % (a, n))

def keepalive():
    while True:
        time.sleep(60)
        if CL.push:
            try: send(CL.push, frame(b'', 3, 0xffffffff), 'ping', quiet=True)
            except OSError as e: log('ping failed', e)

# ---------------------------------------------------------------- local HTTP (127.0.0.1)
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _j(self, o):
        b = json.dumps(o, indent=1).encode(); self.send_response(200)
        self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if self.path.startswith('/reload'):
            ok = reload_logic('http /reload'); return self._j({'reloaded': ok, 'last': LAST_RELOAD})
        r = L('http', self.path)
        if isinstance(r, dict) and r: return self._j(r)
        self._j({'attribution': ATTRIBUTION,
                 'shell': {'version': SHELL_VERSION, 'logic': getattr(LOGIC, 'VERSION', None), 'last_reload': LAST_RELOAD},
                 'source': {'stream_connected': SRC.connected, 'real_bytes': SRC.real_bytes, 'silence_frames': SRC.sil_frames,
                            'reconnects': SRC.reconnects, 'ring_end': RING.end},
                 'receiver': {'connected': bool(CL.cmnd), 'push': bool(CL.push), 'addr': CL.addr and CL.addr[0],
                              'status': CL.status, 'reads': CL.reads, 'pushes': CL.pushes, 'sessions': CL.sessions,
                              'streaming': bool(CL.selected and time.time() - CL.last_read < 4),
                              'lag_s': round((RING.end - CL.base) / BPS, 1) if CL.selected else None},
                 'spotify': {'state': META.state, 'title': META.title, 'artist': META.artist, 'backend_ok': META.ok},
                 'logic_status': L('status', default=None) if hasattr(LOGIC, 'status') else None})

def main():
    log('ntsp_shell %s starting: cmnd %d push %d udp %s name %s backend %s logic %s'
        % (SHELL_VERSION, P_CMND, P_PUSH, UDP_ON, NAME.decode(), BACKEND, LOGIC_PATH))
    log(ATTRIBUTION)
    if not reload_logic('startup'): raise SystemExit('ntsp_logic.py failed to load - not starting')
    for f in (backend_stream, silence_filler, meta_loop, tick_loop, keepalive, logic_watch):
        threading.Thread(target=f, daemon=True).start()
    threading.Thread(target=listener, args=(P_CMND, cmnd_loop), daemon=True).start()
    threading.Thread(target=listener, args=(P_PUSH, push_loop), daemon=True).start()
    if UDP_ON: threading.Thread(target=discovery, daemon=True).start()
    ThreadingHTTPServer(('127.0.0.1', ST_PORT), H).serve_forever()

if __name__ == '__main__': main()

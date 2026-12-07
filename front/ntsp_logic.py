# iReTune originally created by derkenblosh — https://github.com/derkenblosh/iReTune — Support: https://ko-fi.com/derkenblosh
# Additional terms under GPL-3.0 Section 7(b): preserve the attribution line above, unmodified,
# in source headers, the README, and any Appropriate Legal Notices. See ADDITIONAL-TERMS.md.
"""ntsp_logic.py - hot-reloadable NTSP protocol logic for ntsp_shell.py (TX-NR801 Spotify front).

Edit this file and the shell reloads it (mtime change or GET /reload) after compile + selftest(); a failing file is
rejected and the previous logic keeps running. Keep no state in module globals that must survive a reload: use
S.STORE / S.CL / S.META (owned by the shell). Never send firmware opcodes 0x300-0x3ff.

Hooks called by the shell: handle(S, op, body, seq, sock)  on_login(S, conn)  on_status(S, status_json)
                           tick(S)  http(S, path) -> dict|None  selftest(S)  [activated(S, old)  status(S)]
Env: TITLE_FMT "{title}"  ARTIST_FMT "{artist}"  PAUSE_FMT "{title} (paused)"  DISPLAY_PUSH 1  PAUSE_PUSH 1
     PREBUF_SEC 2.0  PLAY_ON_LOGIN auto|always|never  PUSH_MIN_GAP 4  PLAY_KEY ""  SONG_ID 1  FRONT_BUMP_ID 0
     AUTO_RESUME 1 (after a backend restart that left Spotify paused/inactive, ask it to activate+play)
     STANDBY_PAUSE_SEC 8 (receiver stopped reading while it was playing us = standby/input change -> pause Spotify;
                          resumed with activate+play when the receiver logs in again; 0 = off)
     FADE_ENABLE 1  FADE_DOWN_S 0  FADE_HOLD_BEFORE_S 0.35  FADE_HOLD_AFTER_S 1.70  FADE_UP_S 0.4  FADE_IN_S 1.8
     FADE_DROP_OFFSET_BYTES -146000 (playhead at the audible redraw CUT vs read pointer at push; ~-3.65 s on two post-standby
                          tests. Mid-stream /calib was -2.9 s. No fade-down: instant mute, then silent hold, then fade-up.
                          Hold-after is 1.70 s so the ~0.8 s cut plus one extra second of delay stay in the quiet window.)
     The post-standby redraw dropout is masked by lowering the MP3 global_gain of the frames in OUR ring (1 step =
     1.5 dB; frames are self-contained, -reservoir 0) around the dropout, then restarting the stream at the fade-up.
     After a post-standby reconnect, one extra 0x12 play push (same SONG_ID, no bump) goes out 5 s after the
     receiver reports playing, to overwrite the NET AUDIO > Radio "1.Genres" menu. There is no proven text-only
     SRQ (display refresh only happens after a 0x12 play, which makes the receiver re-select and causes a short
     audio gap). Radio cannot be told apart from a normal login, so this applies to any post-standby reconnect.
"""
import math, os, struct, threading, time
from bisect import bisect_left
from urllib.parse import urlparse, parse_qs

VERSION = 'logic-2026-12-06l'
E = os.environ.get
TITLE_FMT = E('TITLE_FMT', '{title}'); ARTIST_FMT = E('ARTIST_FMT', '{artist}'); PAUSE_FMT = E('PAUSE_FMT', '{title} (paused)')
DISPLAY_PUSH = E('DISPLAY_PUSH', '1') == '1'; PAUSE_PUSH = E('PAUSE_PUSH', '1') == '1'
PREBUF = float(E('PREBUF_SEC', '2.0')); PLAY_ON_LOGIN = E('PLAY_ON_LOGIN', 'auto')
PUSH_MIN_GAP = float(E('PUSH_MIN_GAP', '4')); AUTO_RESUME = E('AUTO_RESUME', '1') == '1'
STANDBY_PAUSE = float(E('STANDBY_PAUSE_SEC', '8'))
FADE_ENABLE = E('FADE_ENABLE', '1') == '1'
FADE_DOWN = float(E('FADE_DOWN_S', '0')); FADE_HB = float(E('FADE_HOLD_BEFORE_S', '0.35'))
FADE_HA = float(E('FADE_HOLD_AFTER_S', '1.70')); FADE_UP = float(E('FADE_UP_S', '0.4'))
FADE_DROP_OFFSET = int(E('FADE_DROP_OFFSET_BYTES', '-146000'))
FADE_IN = float(E('FADE_IN_S', '1.8'))
DEVICE_NAMES = {'onkyo tx-nr801', ''}
FILE_SIZE = 2_000_000_000; TAIL = 256 * 1024; BPS = 40000

def _st(S):
    """Persistent logic state in S.STORE (survives reloads)."""
    d = S.STORE
    d.setdefault('song_id', int(E('SONG_ID', '2'))); d.setdefault('bump', E('FRONT_BUMP_ID', '0') == '1')
    d.setdefault('play_key', E('PLAY_KEY', '').encode()[:255])
    d.setdefault('pending', {'why': None, 'due': 0.0, 'start': False})
    d.setdefault('resume_sent', 0.0)
    return d

def streaming(S): return S.CL.selected and time.time() - S.CL.last_read < 4

# ---------------------------------------------------------------- display
def display(S):
    M = S.META
    t = M.title or 'Spotify'; a = M.artist or 'Spotify'; ctx = M.context or 'Spotify'
    f = dict(title=t, artist=a, album=M.album or ctx, context=ctx)
    title = (PAUSE_FMT if M.state == 'paused' else TITLE_FMT).format(**f)
    return title, ARTIST_FMT.format(**f), f['album'], ctx

def cstr(s, n):
    b = (s or '').encode('latin-1', 'replace')[:n - 1]; return b + b'\0' * (n - len(b))
def rec_c4(S):
    t, a, al, g = display(S); r = bytearray(0xC4); sid = _st(S)['song_id']
    struct.pack_into('<IIIII', r, 0, sid, 1, 1, 0, 1)
    r[0x14:0x34] = cstr(t, 32); r[0x34:0x54] = cstr(a, 32); r[0x54:0x74] = cstr(al, 32); r[0x74:0x94] = cstr(g, 32)
    struct.pack_into('<IIII', r, 0xB4, 0, 59, 59, 1); return bytes(r)
def rec_620(S):
    t, a, al, g = display(S); r = bytearray(0x620); sid = _st(S)['song_id']
    r[0:0x104] = cstr('/spotify/live.mp3', 0x104)
    r[0x104:0x184] = cstr(t, 0x80); r[0x184:0x204] = cstr(a, 0x80); r[0x204:0x284] = cstr(al, 0x80); r[0x284:0x304] = cstr(g, 0x80)
    struct.pack_into('<IIIIIII', r, 0x604, 3599000, 1, sid, 1, 1, 1, 1); return bytes(r)

# ---------------------------------------------------------------- MP3 gain (global_gain edit) in our ring
def _bits(buf, base, pos, n):
    v = 0
    for k in range(n):
        q = pos + k; v = (v << 1) | ((buf[base + (q >> 3)] >> (7 - (q & 7))) & 1)
    return v

def _setbits(buf, base, pos, n, val):
    for k in range(n):
        q = pos + k; bit = (val >> (n - 1 - k)) & 1; i = base + (q >> 3); m = 1 << (7 - (q & 7))
        buf[i] = (buf[i] | m) if bit else (buf[i] & ~m)

def lower_global_gain(buf, i, steps):
    """Lower every granule/channel global_gain of the MPEG-1 Layer III frame at buf[i] by `steps` (1.5 dB each)."""
    if i + 40 > len(buf) or buf[i] != 0xFF or (buf[i + 1] & 0xFE) != 0xFA: return False
    mono = (buf[i + 3] >> 6) == 3; base = i + (4 if buf[i + 1] & 1 else 6); nch = 1 if mono else 2
    pos = 9 + (5 if mono else 3) + 4 * nch
    for gr in range(2):
        for ch in range(nch):
            gp = pos + (gr * nch + ch) * 59 + 21
            _setbits(buf, base, gp, 8, max(0, _bits(buf, base, gp, 8) - steps))
    return True

def steps_for(g):
    return 0 if g >= 0.999 else (255 if g <= 1e-9 else min(255, int(round(-4 * math.log2(g)))))

def sched_add(S, p0, p1, g0, g1):
    _st(S).setdefault('gsched', []).append((int(p0), int(p1), float(g0), float(g1)))

def sched_notch(S, pl):
    if pl['down1'] > pl['down0']: sched_add(S, pl['down0'], pl['down1'], 1.0, 0.0)
    sched_add(S, pl['down1'], pl['hold1'], 0.0, 0.0)
    sched_add(S, pl['hold1'], pl['up1'], 0.0, 1.0)

def gain_at(segs, pos):
    """Last matching segment wins, so a later notch overrides an overlapping start fade-in."""
    found = None
    for p0, p1, g0, g1 in segs:
        if p0 <= pos < p1:
            sh = 0.5 * (1 - math.cos(math.pi * (pos - p0) / max(1, p1 - p0))); found = g0 + (g1 - g0) * sh
    return found

def serve_gain(S, a, b):
    """Called by the read handler just before ring bytes [a, b) are served: edit the global_gain of each not yet
    edited frame that starts in range and falls inside a scheduled ramp. Real-time streaming means the receiver reads
    close to the live edge, so gain has to be applied at serve time, not ahead of time."""
    st = _st(S); segs = st.get('gsched')
    if not segs: return 0
    R = S.RING; done = st.setdefault('gdone', set()); n = 0
    with R.cv:
        k = bisect_left(R.starts, a - 1100)
        while k < len(R.starts) and R.starts[k] < b:
            ps = R.starts[k]; k += 1
            if ps in done or ps < R.start: continue
            g = gain_at(segs, ps)
            if g is None: continue
            if lower_global_gain(R.buf, ps - R.start, steps_for(g)): done.add(ps); n += 1
    if len(segs) > 12: del segs[:-12]
    if len(done) > 4000: st['gdone'] = set(x for x in done if x > R.end - 40 * BPS)
    return n

def plan_notch(S, cs):
    """Quiet window for a redraw dropout starting at ring position cs: fade down, silent hold, restart at fade-up."""
    r = BPS; d = int(FADE_DOWN * r); hb = int(FADE_HB * r); ha = int(FADE_HA * r); u = int(FADE_UP * r)
    return dict(down0=cs - hb - d, down1=cs - hb, hold1=cs + ha, up1=cs + ha + u)

def read_ptr(S):
    """(time, ring position just after the receiver's last read)"""
    rd = _st(S).get('rd'); return rd if rd else (0.0, None)

def trace(S, ev, **kw):
    t = _st(S).setdefault('trace', []); t.append(dict(t=round(time.time(), 3), ev=ev, **kw)); del t[:-60]

# ---------------------------------------------------------------- pushes
def push_play(S, why):
    CL = S.CL; st = _st(S)
    if not CL.push: S.log('play push skipped (%s): receiver not connected' % why); return False
    if st['bump']: st['song_id'] = st['song_id'] % 1000 + 1
    rec = bytearray(0x210)
    struct.pack_into('<iiiIi', rec, 0, 0, 0, 0, 0x12, st['song_id'])          # SRQ type 0x12 "play" (never 0x3xx)
    rec[0x14:0x14 + len(st['play_key'])] = st['play_key']
    struct.pack_into('<i', rec, 0x114, 1)
    CL.last_push = time.time(); CL.pushes += 1
    try:
        S.send(CL.push, S.frame(bytes(rec), 0, 0), 'PLAY push #%d id=%d (%s) -> "%s" / "%s"' % ((CL.pushes, st['song_id'], why) + display(S)[:2]))
        return True
    except OSError as e: S.log('play push failed', e); return False

def request_refresh(S, why, start=False, delay=1.5):
    if not (DISPLAY_PUSH or start): return
    p = _st(S)['pending']
    p['why'] = why; p['start'] = p['start'] or start
    p['due'] = max(time.time() + delay, S.CL.last_push + PUSH_MIN_GAP)

def standby_check(S):
    """Receiver was streaming and stopped reading (standby, input change, network loss): pause Spotify once."""
    CL = S.CL; st = _st(S)
    if not STANDBY_PAUSE or not CL.last_read: return
    idle = time.time() - CL.last_read
    if idle < STANDBY_PAUSE or st.get('standby_read') == CL.last_read: return
    st['standby_read'] = CL.last_read                              # once per stop
    if S.META.state not in ('playing', 'buffering'): return
    if time.time() - CL.last_push < 10: return                     # a play push is re-selecting; not standby
    st['standby_paused'] = time.time()
    S.log('receiver stopped reading %.0f s ago (standby/input change?) cmnd=%s push=%s -> pausing Spotify'
          % (idle, bool(CL.cmnd), bool(CL.push)))
    def go():
        try: S.log('standby pause:', S.http_get('/pause', 5)[:60])
        except Exception as e: S.log('standby pause failed', repr(e))
    threading.Thread(target=go, daemon=True).start()

def post_standby_tick(S):
    """After a standby reconnect, one display re-push once the first play has settled; its audio dropout is masked by
    a gain notch placed (just in time) around where the receiver will be playing when its redraw gap starts."""
    st = _st(S); ps = st.get('post_standby'); CL = S.CL
    if not ps or ps.get('conn') != CL.conn_id or not ps.get('play_at') or not CL.push: return
    if S.META.state not in ('playing', 'paused'): return
    now = time.time(); t_push = ps['play_at'] + 5.0
    if FADE_ENABLE and not ps.get('fade_done'):
        lead = FADE_DOWN + FADE_HB + 0.6 + max(0.0, -FADE_DROP_OFFSET / BPS)      # plan must precede the notch being read
        if now < t_push - lead: return
        t_read, pos = read_ptr(S); ps['fade_done'] = True; ps['push_at'] = t_push
        if pos is None or now - t_read > 2.0 or not streaming(S):
            S.log('post-standby fade skipped: no fresh read pointer')
        else:
            proj = pos + int((t_push - t_read) * BPS); pl = plan_notch(S, proj + FADE_DROP_OFFSET)
            if pl['down0'] < pos + int(0.3 * BPS):
                S.log('post-standby fade skipped: notch start %d already behind read pointer %d' % (pl['down0'], pos))
            else:
                sched_notch(S, pl); st['fade'] = dict(plan=pl, push_t=None, sel=False, proj=proj)
                S.log('post-standby fade scheduled: notch %d..%d (silent to %d, up to %d), ptr %d (+%.1f s), push in %.1f s'
                      % (pl['down0'], pl['down1'], pl['hold1'], pl['up1'], pos, (pl['down0'] - pos) / BPS, t_push - now))
                trace(S, 'fade-scheduled', plan=pl, ptr=pos, end=S.RING.end, push_in=round(t_push - now, 2))
    push_at = ps.get('push_at', t_push if not FADE_ENABLE else None)
    if push_at is None or now < push_at: return
    t_read, pos = read_ptr(S)
    if st.get('fade'): st['fade']['push_t'] = now
    trace(S, 'push', ptr=pos, end=S.RING.end, lag=round((S.RING.end - (pos or 0)) / BPS, 2))
    CL.unanswered += 1; push_play(S, 'post-standby display'); st.pop('post_standby', None)

def tick(S):
    standby_check(S)
    post_standby_tick(S)
    CL = S.CL; p = _st(S)['pending']
    why = p['why']
    if not why or time.time() < p['due']: return
    start = p['start']; p['why'] = None; p['start'] = False
    if not CL.push or CL.login_done != CL.conn_id: return
    if not start and not streaming(S): return
    if S.META.state not in ('playing', 'paused'): return
    if start and CL.unanswered >= 3: S.log('refresh skipped: 3 pushes without playback'); return
    CL.use_mark = (why == 'track change'); CL.unanswered += 1
    push_play(S, why)

# ---------------------------------------------------------------- backend status
def on_status(S, j):
    M = S.META; s = j.get('spotify') or {}; so = j.get('soloist') or {}
    art = (s.get('artist') or '').strip()
    if art.lower() in DEVICE_NAMES: art = ''
    new = dict(state=s.get('state') or 'idle', title=(s.get('title') or '').strip(), artist=art,
               album=(s.get('album') or '').strip(), context=(s.get('context') or '').strip(), uri=s.get('uri') or '')
    was_down = not M.ok; down_since = M.down_since
    if not M.ok: S.log('backend status ok: %s | %s / %s' % (new['state'], new['title'], new['artist']))
    M.ok = True; M.at = time.time(); M.raw = j
    key = new['uri'] or (new['title'], new['artist'])
    old_state = M.state
    for k, v in new.items(): setattr(M, k, v)
    if key != M.track_key:
        if M.track_key is not None:
            M.mark = S.RING.end - BPS; M.changed_at = time.time()
            S.log('track -> %s / %s [%s]' % (M.title, M.artist, M.context or M.album))
            request_refresh(S, 'track change')
        M.track_key = key
    if new['state'] != old_state:
        S.log('spotify state %s -> %s' % (old_state, new['state']))
        if new['state'] == 'playing' and not streaming(S): request_refresh(S, 'spotify playing', start=True)
        elif PAUSE_PUSH and streaming(S) and (new['state'] == 'paused' or old_state == 'paused'): request_refresh(S, 'pause/resume')
    if new['state'] == 'playing': M.last_ok_state = 'playing'; M.down_since = None
    elif new['state'] in ('paused', 'idle') and M.last_ok_state == 'playing' and was_down and M.ever_ok:
        # backend just came back (restart/update) and Soloist is no longer playing: resume what was playing
        st = _st(S)
        if AUTO_RESUME and time.time() - st['resume_sent'] > 30 and (down_since is None or time.time() - down_since < 600):
            st['resume_sent'] = time.time()
            threading.Thread(target=_resume, args=(S, so.get('active')), daemon=True).start()
    elif new['state'] in ('paused', 'idle') and not was_down:
        M.last_ok_state = new['state']                             # user paused: don't auto-resume later
    M.ever_ok = True

def _resume(S, active):
    time.sleep(2)
    try:
        r = S.http_get('/activate_play', 5)
        S.log('auto-resume after backend restart (soloist active=%s): %s' % (active, r[:80]))
    except Exception as e:
        S.log('auto-resume: /activate_play failed (%r); trying /play_spotify' % e)
        try: S.http_get('/play_spotify', 5)
        except Exception as e2: S.log('auto-resume failed', repr(e2))

# ---------------------------------------------------------------- protocol
def handle(S, op, body, seq, sock):
    CL = S.CL; st0 = struct.pack('<i', 0)
    a = lambda i: struct.unpack_from('<i', body, 4 * i)[0] if len(body) >= 4 * (i + 1) else None
    def reply(payload, what, quiet=False): S.send(sock, S.frame(payload, 4, seq), what, quiet)
    if 0x300 <= op <= 0x3ff: return reply(struct.pack('<i', -1), 'fw refuse')
    if op == 0x0a:
        CL.status = a(1); S.log('  receiver status %s (1=playing 2=idle)' % CL.status)
        if CL.status == 1:
            CL.unanswered = 0
            ps = _st(S).get('post_standby')
            if ps and ps.get('conn') == CL.conn_id and ps.get('play_at') is None:
                ps['play_at'] = time.time()
                S.log('post-standby: receiver playing; one display re-push in 5 s (id=%d, no bump)' % _st(S)['song_id'])
        elif CL.status == 2 and S.META.state == 'playing' and CL.login_done == CL.conn_id:
            request_refresh(S, 'receiver idle while Spotify playing', start=True, delay=4)
    if op in (0x0b, 0x0a) and CL.login_done != CL.conn_id:
        CL.login_done = CL.conn_id
        conn = CL.conn_id; threading.Thread(target=lambda: (time.sleep(3), S.call('on_login', conn)), daemon=True).start()
    if op == 0x0e and len(body) > 4:
        name = body[4:].split(b'\0', 1)[0].decode('latin-1', 'replace').strip()
        if name:
            _st(S)['client_name'] = name
            S.log('  client name %r' % name)
    if op == 0x0c and len(body) >= 8:
        _st(S)['product_id'] = '%08X' % (a(1) & 0xffffffff); S.log('  product id %s' % _st(S)['product_id'])
    if op == 0x0d and len(body) >= 8:
        _st(S)['firmware_id'] = '%08X' % (a(1) & 0xffffffff); S.log('  firmware id %s' % _st(S)['firmware_id'])
    if op == 0x800: return reply(st0 + b'http://www.onkyo.net/\0', 'PresURL')
    if op == 0x08: return reply(struct.pack('<I', S.VER), 'Version %#x' % S.VER)
    if op in (0x0e, 0x600, 0x601, 0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x700, 0x42, 0x1000a, 0x10009):
        return reply(st0, 'ok op=%#x' % op, quiet=(op == 0x700))
    if op in (0x03, 0x35, 0x10003, 0x10035, 0x30):
        items = 1 if (a(1) or 0) == 0 else 0
        rec = rec_620(S) if op in (0x35, 0x10035) else rec_c4(S)
        return reply(struct.pack('<ii', items, 0) + (rec if items else b''), 'list "%s" / "%s"' % display(S)[:2])
    if op in (0x05, 0x10005):
        t, ar, al, g = display(S); blk = bytearray(256)
        tag = b'TAG' + cstr(t, 31)[:30] + cstr(ar, 31)[:30] + cstr(al, 31)[:30] + b'2026' + bytes(30) + b'\x0c'
        blk[:len(tag)] = tag
        return reply(struct.pack('<II', 0, FILE_SIZE) + bytes(blk), 'info size=%d' % FILE_SIZE)
    if op in (0x0f, 0x1000f): return reply(struct.pack('<ii', 1, 0) + rec_c4(S), 'get1')
    if op in (0x04, 0x10004, 0x10007, 0x1000b):
        R = S.RING; live = R.end; lo = live - int(PREBUF * BPS); M = S.META
        if CL.use_mark and M.mark and live - 6 * BPS <= M.mark <= lo: tgt, why = M.mark, 'track start'
        else: tgt, why = lo, 'live-%.1fs' % PREBUF
        CL.use_mark = False
        _f = _st(S).get('fade')
        if _f and _f.get('push_t') and not _f.get('sel') and time.time() - _f['push_t'] < 6:
            _f['sel'] = True; _b = _f['plan']['down1']
            if R.start <= _b <= R.end - int(1.0 * BPS): tgt, why = _b, 'fade-hold restart'
            else: S.log('  fade: restart pos %d outside ring window; using live select' % _b)
            trace(S, 'select', base=tgt, why=why)
        _s = _st(S)
        if _s.pop('start_fade', False) and why not in ('fade-up restart', 'fade-hold restart') and FADE_ENABLE and FADE_IN > 0:
            # After a reconnect the receiver often burst-reads the 2 s prebuf and starts playing near the live
            # edge, so a ramp on only [tgt, tgt+1.8 s] is skipped. Keep the prebuf silent and ramp the 1.8 s
            # that begins at the live edge (the first audio actually heard).
            p_live = live; p1 = p_live + int(FADE_IN * BPS)
            if p_live > tgt + int(0.2 * BPS): sched_add(S, tgt, p_live, 0.0, 0.0)
            sched_add(S, p_live, p1, 0.0, 1.0)
            S.log('  start fade-in scheduled: silent %d..%d, ramp %d..%d (%.1f s at live edge)' % (tgt, p_live, p_live, p1, FADE_IN))
            trace(S, 'start-fade', p0=tgt, live=p_live, p1=p1)
        CL.base = R.aligned(max(R.start, tgt)); CL.selected = True; CL.reads = 0
        S.log('  SELECT base=%d (%s, %.1f s behind live)' % (CL.base, why, (live - CL.base) / BPS))
        return reply(st0, 'select ok')
    if op == 0x06 or (op & 0xffff) == 0x06:
        if len(body) >= 20 and op != 0x06: off = (a(1) & 0xffffffff) | (a(2) << 32); size = a(3)
        elif len(body) >= 20: off = struct.unpack_from('<Q', body, 4)[0]; size = struct.unpack_from('<I', body, 12)[0]
        else: off, size = a(1) & 0xffffffff, a(2)
        size = max(0, min(size, 65536))
        if not CL.selected: return reply(struct.pack('<i', -3), 'read: nothing selected')
        CL.last_read = time.time(); CL.reads += 1
        _s = _st(S)
        if off >= FILE_SIZE - TAIL:
            data = bytes(min(size, max(0, FILE_SIZE - off))); what = 'tail probe off=%d size=%d' % (off, size)
        else:
            _R = S.RING; _a = CL.base + off; _dl = time.time() + 6.0
            with _R.cv:                                   # ring reads block at the live edge: wait first, then edit what exists
                while _R.end < _a + size and time.time() < _dl: _R.cv.wait(0.2)
                serve_gain(S, _a, _a + size)
            data = S.RING.read(CL.base + off, size)
            what = 'read off=%d size=%d -> %d (lag %.1f s)' % (off, size, len(data), (S.RING.end - CL.base - off) / BPS)
        _end = CL.base + off + len(data); _s['rd'] = (CL.last_read, _end); _c = _s.get('calib')   # position actually served
        if _c and not _c.get('q_read_t') and _end >= _c['q']: _c['q_read_t'] = CL.last_read; trace(S, 'marker-read', pos=_end)
        return S.send(sock, S.frame(st0 + data, 4, seq), what, quiet=CL.reads > 8 and CL.reads % 1000)
    if op == 0x01: CL.selected = False; return reply(st0, 'close')
    if op == 0x07: return reply(bytes(0x210), 'event none', quiet=True)
    if op == 0x10000: return reply(st0 + struct.pack('<I', int(time.time())), 'time')
    S.log('  unknown op %#x -> status 0' % op); return reply(st0, 'unknown ok')

def on_login(S, conn):
    if conn != S.CL.conn_id: return
    st = _st(S); st['start_fade'] = True; sp = st.pop('standby_paused', None)  # first select of this session fades in
    if sp and time.time() - sp < 4 * 3600:
        # Login ops after a Radio-menu reconnect match a normal login, so Radio cannot be distinguished.
        # Apply the delayed display re-push on any post-standby reconnect (same song id, bump left off).
        st['post_standby'] = {'conn': conn, 'play_at': None, 'pushed': 0}
        if S.META.state != 'playing':
            S.log('receiver back after standby pause -> activate+play (display re-push after it reports playing)')
            try: S.log('resume:', S.http_get('/activate_play', 20)[:80])
            except Exception as e: S.log('resume failed', repr(e))
            return                                                 # state->playing triggers the start push
        S.log('receiver back after standby pause (already playing) -> will re-push display')
    if PLAY_ON_LOGIN == 'always' or (PLAY_ON_LOGIN == 'auto' and S.META.state == 'playing'):
        S.CL.unanswered += 1; push_play(S, 'receiver login')
    else: S.log('receiver logged in; Spotify %s -> waiting for playback' % S.META.state)

# ---------------------------------------------------------------- HTTP extras
def compat_state(S):
    """Live session snapshot for a compatibility report. No addresses."""
    st = _st(S); CL = S.CL
    return {
        'front_logic': VERSION,
        'receiver_name': st.get('client_name') or None,
        'product_id': st.get('product_id'),
        'firmware_id': st.get('firmware_id'),
        'protocol_version': '0x%08X' % S.VER,
        'sessions': CL.sessions,
        'connected': bool(CL.cmnd),
        'login_ok': bool(CL.login_done) and CL.login_done == CL.conn_id,
        'playback_status': {1: 'playing', 2: 'idle'}.get(CL.status),
        'standby_reconnect_armed': bool(st.get('post_standby')),
    }

def http(S, path):
    st = _st(S)
    if path.startswith('/compat'): return compat_state(S)
    if path.startswith('/push'): return {'pushed': push_play(S, 'http /push')}
    if path.startswith('/refresh'): request_refresh(S, 'http /refresh', delay=0); return {'queued': True}
    if path.startswith('/srq'):
        # session-safe experiment: ?id=N  ?key=STR  ?bump=0|1  then one play push (type 0x12 only)
        q = parse_qs(urlparse(path).query, keep_blank_values=True)
        try:
            if 'id' in q: st['song_id'] = int(q['id'][0])
            if 'key' in q: st['play_key'] = q['key'][0].encode('latin-1', 'replace')[:255]
            if 'bump' in q: st['bump'] = q['bump'][0] == '1'
        except Exception as e: return {'error': repr(e)}
        ok = push_play(S, 'http /srq') if q.get('push', ['1'])[0] == '1' else None
        return {'pushed': ok, 'id': st['song_id'], 'key': st['play_key'].decode('latin-1'), 'bump': st['bump']}
    if path.startswith('/postsim'):          # test hook: behave as if the receiver just reported "playing" after a standby reconnect
        st['post_standby'] = {'conn': S.CL.conn_id, 'play_at': time.time(), 'pushed': 0}; st.pop('fade', None)
        return {'post_standby': True, 'push_in_s': 5.0}
    if path.startswith('/calib'):
        # calibration: silent marker notch ahead of the read pointer, then a normal id-2 play push; mic decides the offset
        q = parse_qs(urlparse(path).query)
        if 'show' in q:
            c = st.get('calib') or {}; dn = sorted(st.get('gdone', ())); w = [x for x in dn if c and c['q'] - 30000 <= x <= c['q'] + 30000]
            return {'calib': c, 'trace': st.get('trace', [])[-30:], 'edited_in_window': len(w), 'edited_rel': [round((x - c['q']) / BPS, 3) for x in w] if c else [],
                    'gsched': st.get('gsched', [])[-3:]}
        ahead = float(q.get('ahead', ['2.0'])[0]); pushin = float(q.get('push', ['6.0'])[0]); mark = float(q.get('mark', ['0.2'])[0])
        t_read, pos = read_ptr(S)
        if pos is None or time.time() - t_read > 2.0: return {'error': 'no fresh read pointer'}
        qm = pos + int(ahead * BPS); h = int(mark * BPS / 2); rr = int(0.1 * BPS)
        sched_add(S, qm - h - rr, qm - h, 1.0, 0.0); sched_add(S, qm - h, qm + h, 0.0, 0.0); sched_add(S, qm + h, qm + h + rr, 0.0, 1.0); n = 3
        st['calib'] = dict(q=qm, q_read_t=None, ptr0=pos, t0=round(time.time(), 3), frames=n, mark_s=mark)
        trace(S, 'marker-placed', q=qm, ptr=pos)
        def go():
            time.sleep(pushin); tr, pp = read_ptr(S)
            st['calib']['push_t'] = round(time.time(), 3); st['calib']['ptr_at_push'] = pp
            trace(S, 'calib-push', ptr=pp, end=S.RING.end, lag=round((S.RING.end - (pp or 0)) / BPS, 2)); st['fade'] = None; push_play(S, 'calib')
        threading.Thread(target=go, daemon=True).start()
        return {'marker_pos': qm, 'frames': n, 'ptr': pos, 'push_in_s': pushin}
    return None

def status(S):
    st = _st(S); t, a, al, g = display(S)
    return {'version': VERSION, 'display': {'title': t, 'artist': a, 'album': al}, 'song_id': st['song_id'],
            'bump': st['bump'], 'play_key': st['play_key'].decode('latin-1'), 'streaming': streaming(S),
            'post_standby': st.get('post_standby')}

def activated(S, old):
    _st(S)

# ---------------------------------------------------------------- self-test (runs before every swap-in)
def selftest(S):
    class FakeSock:
        def __init__(self): self.out = b''
        def sendall(self, b): self.out += b
    class FakeS:                                                  # isolated copy: never touches real sockets/state
        pass
    T = FakeS(); T.__dict__.update(S.__dict__)
    T.STORE = {}; T.log = lambda *a: None
    T.send = lambda sock, data, what, quiet=False: sock.sendall(data)
    class NS:
        def __init__(self, **k): self.__dict__.update(k)
    T.CL = NS(cmnd=None, push=None, addr=None, conn_id=1, selected=False, base=0, last_read=0.0, status=None, reads=0,
              last_push=0.0, pushes=0, unanswered=0, login_done=1, use_mark=False, sessions=0, lock=threading.Lock())
    T.META = NS(state='playing', title='Test Title', artist='Test Artist', album='Album', context='', uri='u', ok=True,
                at=0.0, raw={}, track_key='u', mark=None, changed_at=0.0, ever_ok=True, last_ok_state='playing', down_since=None)
    def rep(op, body):
        fs = FakeSock(); handle(T, op, struct.pack('<I', op) + body, 0, fs)
        assert fs.out[:4] == b'NTSP', 'no NTSP frame for op %#x' % op
        return fs.out[24:]
    assert rep(0x800, b'')[4:25] == b'http://www.onkyo.net/'
    lst = rep(0x03, struct.pack('<II', 0, 1) + bytes(256))
    assert struct.unpack_from('<i', lst)[0] == 1 and b'Test Title' in lst and b'Test Artist' in lst, 'list record'
    info = rep(0x05, struct.pack('<I', 1)); assert struct.unpack_from('<II', info) == (0, FILE_SIZE) and info[8:11] == b'TAG'
    assert rep(0x04, struct.pack('<I', 1) + bytes(256)) == struct.pack('<i', 0) and T.CL.selected
    tp = rep(0x06, struct.pack('<II', FILE_SIZE - 128, 3)); assert tp == struct.pack('<i', 0) + bytes(3), 'tail probe'
    assert rep(0x0b, struct.pack('<I', 45)) == struct.pack('<i', 0)
    assert rep(0x350, b'') == struct.pack('<i', -1), 'fw op must be refused'
    ps = FakeSock(); T.CL.push = ps; assert push_play(T, 'selftest')
    assert struct.unpack_from('<I', ps.out, 24 + 12)[0] == 0x12, 'play push type'
    assert http(T, '/srq?id=7&push=0')['id'] == 7
    on_status(T, {'spotify': {'state': 'playing', 'title': 'X', 'artist': 'Onkyo TX-NR801'}})
    assert display(T)[1] == 'Spotify', 'device name must not show as artist'
    calls = []; T.http_get = lambda path, timeout=3: calls.append(path) or b'{}'
    T.CL.selected = True; T.CL.last_read = time.time() - 60; T.CL.last_push = 0; T.META.state = 'playing'
    standby_check(T); time.sleep(0.05); assert calls == ['/pause'] and T.STORE.get('standby_paused'), 'standby pause'
    standby_check(T); time.sleep(0.05); assert calls == ['/pause'], 'standby pause must fire once'
    T.META.state = 'paused'; T.CL.login_done = T.CL.conn_id; on_login(T, T.CL.conn_id)
    assert calls[-1] == '/activate_play' and T.STORE.get('post_standby'), 'resume after standby'
    assert T.STORE.get('start_fade'), 'login must request a start fade-in'
    sid = T.STORE['song_id']; T.CL.push = FakeSock(); T.CL.pushes = 0
    handle(T, 0x0a, struct.pack('<II', 0x0a, 1), 0, FakeSock())
    assert T.STORE['post_standby']['play_at'] and T.STORE['song_id'] == sid
    T.STORE['post_standby']['play_at'] = time.time() - 2; tick(T)
    assert T.CL.pushes == 0, 'display re-push must wait 5 s'
    T.STORE['post_standby'].pop('fade_done', None); T.STORE['post_standby'].pop('push_at', None)
    T.STORE['post_standby']['play_at'] = time.time() - 5.1; tick(T)
    assert T.CL.pushes == 1 and T.STORE['song_id'] == sid and T.STORE['bump'] is False and 'post_standby' not in T.STORE, 'one re-push keeps id then clears'
    tick(T); assert T.CL.pushes == 1, 'no second re-push'
    # gain engine: edits a synthetic MPEG-1 L3 header safely and only in range
    fr = bytearray(b"\xff\xfb\xe0\x44" + bytes(1040));
    assert lower_global_gain(fr, 0, 0) and steps_for(1.0) == 0 and steps_for(0.5) == 4 and steps_for(0.0) == 255
    assert not lower_global_gain(bytearray(b'\x00' * 100), 0, 3), 'non-frame must be rejected'
    pl = plan_notch(T, 1_000_000); assert pl['down0'] <= pl['down1'] < pl['hold1'] < pl['up1']
    assert pl['down0'] == pl['down1'], 'default FADE_DOWN_S is 0 (instant mute, no ramp down)'
    assert (pl['hold1'] - pl['down1']) / BPS == FADE_HA + FADE_HB or abs((pl['hold1'] - pl['down1']) / BPS - (FADE_HA + FADE_HB)) < 0.01
    R2 = type(S.RING)(); gf = bytearray(b"\xff\xfb\xe0\x44" + bytes(1040))
    for gr in range(2):
        for ch in range(2): _setbits(gf, 4, 20 + (gr * 2 + ch) * 59 + 21, 8, 150)
    R2.add_frames([bytes(gf) for _ in range(60)]); T2 = FakeS(); T2.__dict__.update(T.__dict__); T2.RING = R2
    T2.STORE = {}; sched_add(T2, R2.start, R2.end, 1.0, 0.0); assert serve_gain(T2, R2.start, R2.end) == 60 and serve_gain(T2, R2.start, R2.end) == 0
    g_first = _bits(R2.buf, 4, 20 + 21, 8); g_last = _bits(R2.buf, 4 + 59 * 1044, 20 + 21, 8)
    assert g_first == 150 and g_last < 120, 'gain ramp must lower later frames (%d %d)' % (g_first, g_last)
    return True

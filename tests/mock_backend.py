#!/usr/bin/env python3
"""Mock iReTune bridge (env FRONT_DIR = dir holding ntsp_shell.py, default ../front): /stream.mp3 (silence frames, real time), /status ("Song k" every TRACK_SECS, paused when k%4==3),
/activate_play. Usage: port track_secs [restarted]  ('restarted' = come up paused/inactive until /activate_play)"""
import json, sys, time, os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
sys.path.insert(0, os.environ.get('FRONT_DIR') or os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'front'))
os.environ.setdefault('FRONT_LOG', '/dev/null')
from ntsp_shell import SILENCE
port = int(sys.argv[1]); TS = float(sys.argv[2]); T0 = time.time()
HELD = len(sys.argv) > 3 and sys.argv[3] == 'restarted'
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        global HELD
        if self.path.startswith('/stream.mp3'):
            self.send_response(200); self.end_headers(); n = 0; t = time.time() - 1.0; i = 0
            try:
                while True:
                    due = int((time.time() - t) * 44100 / 1152) - n
                    for _ in range(max(0, due)): self.wfile.write(SILENCE[i % len(SILENCE)]); i += 1; n += 1
                    time.sleep(0.05)
            except OSError: return
        if self.path.startswith('/activate_play'):
            HELD = False; print('MOCK: /activate_play called', flush=True); o = {'result': ['activate rc=0', 'play rc=0']}
        else:
            k = int((time.time() - T0) // TS)
            st = 'paused' if (HELD or k % 4 == 3) else 'playing'
            o = {'spotify': {'state': st, 'title': 'Song %d' % k, 'artist': 'Onkyo TX-NR801' if k == 0 else 'Artist %d' % k,
                             'album': 'Album %d' % k, 'uri': 'spotify:track:%d' % k}, 'soloist': {'active': not HELD}}
        b = json.dumps(o).encode()
        self.send_response(200); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
ThreadingHTTPServer(('127.0.0.1', port), H).serve_forever()

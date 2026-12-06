#!/bin/bash
# Self-contained smoke test (Linux/macOS, no root, no real receiver, no Spotify): runs the front against a mock bridge
# and a fake receiver on alternate ports, then exercises discovery guards, hot reload (good / syntax error /
# failed selftest / mtime watcher) and a bridge restart. Takes ~75 s. Output goes to tests/out/.
set -u; cd "$(dirname "$0")"; ROOT=$(cd .. && pwd); T=$PWD/out; rm -rf "$T"; mkdir -p "$T/front"
cp "$ROOT"/front/ntsp_shell.py "$ROOT"/front/ntsp_logic.py "$ROOT"/front/silence.mp3 "$T/front/"
export FRONT_DIR="$T/front"
CP=62096; PP=62097; SP=18099; MP=18097
st() { curl -s 127.0.0.1:$SP/status; }
python3 mock_backend.py $MP 10 > "$T/mock1.log" 2>&1 & MOCK=$!
FRONT_NAME=SmokeTest FRONT_CMND=$CP FRONT_PUSH=$PP FRONT_STATUS_PORT=$SP BACKEND=http://127.0.0.1:$MP FRONT_LOG="$T/front.log" \
  FRONT_LOGIC="$T/front/ntsp_logic.py" python3 "$T/front/ntsp_shell.py" > /dev/null 2>&1 & SH=$!
sleep 2
python3 - <<PY | tee "$T/discovery.log"
import socket, struct
# a probe from 127.0.0.1 is "local" and must be ignored (loop guard)
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(1.5); s.sendto(b'NTSP', ('127.0.0.1', $CP))
try: s.recvfrom(2048); print('DISC_IGNORE_LOCAL FAIL')
except socket.timeout: print('DISC_IGNORE_LOCAL PASS')
PY
python3 fake_receiver.py 127.0.0.1 $CP $PP 90 "$T/out.mp3" > "$T/recv.log" 2>&1 & RX=$!
sleep 20
LG="$T/front/ntsp_logic.py"
sed -i "s/^VERSION = .*/VERSION = 'logic-test-v2'/" $LG; curl -s 127.0.0.1:$SP/reload > "$T/reload_good.json"; sleep 5
cp $LG "$T/logic.good"; echo 'def broken(:' >> $LG; curl -s 127.0.0.1:$SP/reload > "$T/reload_bad_syntax.json"; sleep 5
cp "$T/logic.good" $LG; sed -i "s#b'http://www.onkyo.net/\\\\0', 'PresURL'#b'http://bad/\\\\0', 'PresURL'#" $LG
curl -s 127.0.0.1:$SP/reload > "$T/reload_bad_selftest.json"; sleep 3
cp "$T/logic.good" $LG; echo 'raise RuntimeError("boom at import")' >> $LG; sleep 4
cp "$T/logic.good" $LG; sed -i "s/^VERSION = .*/VERSION = 'logic-test-v3'/" $LG; sleep 4
st > "$T/status_after_reloads.json"
sleep 4; kill $MOCK; sleep 6
python3 mock_backend.py $MP 10 restarted > "$T/mock2.log" 2>&1 & MOCK=$!
sleep 15; st > "$T/status_after_restart.json"
wait $RX; st > "$T/status_end.json"; kill $SH $MOCK 2>/dev/null
python3 - "$T" <<'PY'
import json, sys, re
T = sys.argv[1]; ok = True
def chk(name, cond):
    global ok; ok &= bool(cond); print(('PASS ' if cond else 'FAIL ') + name)
j = lambda f: json.load(open(T + '/' + f))
chk('discovery loop guard (local probe ignored)', 'DISC_IGNORE_LOCAL PASS' in open(T + '/discovery.log').read())
chk('good reload accepted', j('reload_good.json').get('reloaded') is True)
chk('syntax-error logic rejected', j('reload_bad_syntax.json').get('reloaded') is False)
chk('failed-selftest logic rejected', j('reload_bad_selftest.json').get('reloaded') is False)
a = j('status_after_reloads.json'); chk('mtime watcher loaded v3, receiver session kept', a['shell']['logic'] == 'logic-test-v3' and a['receiver']['connected'])
r = open(T + '/recv.log').read(); chk('fake receiver played and read audio', 'PLAY ->' in r and re.search(r'read (\d+) B', r) and int(re.search(r'read (\d+) B', r).group(1)) > 500000)
chk('no slow reads (stream never stalled)', 'slow reads 0' in r)
chk('auto-activate after bridge restart', 'activate_play called' in open(T + '/mock2.log').read())
print('SMOKE', 'PASS' if ok else 'FAIL'); sys.exit(0 if ok else 1)
PY

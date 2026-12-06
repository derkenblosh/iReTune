#!/bin/bash
# Optional (Linux, needs sudo + iproute2): checks the 128-byte discovery reply from a foreign IP via a network namespace.
set -u; cd "$(dirname "$0")"; ROOT=$(cd .. && pwd); T=$(mktemp -d)
cp "$ROOT"/front/ntsp_shell.py "$ROOT"/front/ntsp_logic.py "$ROOT"/front/silence.mp3 "$T/"
FRONT_NAME=DiscTest FRONT_CMND=62196 FRONT_PUSH=62197 FRONT_STATUS_PORT=18199 BACKEND=http://127.0.0.1:1 FRONT_LOG=$T/f.log python3 $T/ntsp_shell.py >/dev/null 2>&1 & SH=$!
sleep 2
sudo ip netns add ntsptest 2>/dev/null; sudo ip link add vt0 type veth peer name vt1 2>/dev/null; sudo ip link set vt1 netns ntsptest
sudo ip addr add 10.99.0.1/24 dev vt0; sudo ip link set vt0 up
sudo ip netns exec ntsptest ip addr add 10.99.0.2/24 dev vt1; sudo ip netns exec ntsptest ip link set vt1 up; sudo ip netns exec ntsptest ip link set lo up
sudo ip netns exec ntsptest python3 - <<'PY'
import socket, struct
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(1.5); s.bind(('10.99.0.2', 2049))
def probe(d):
    s.sendto(d, ('10.99.0.1', 62196))
    try: return s.recvfrom(2048)[0]
    except socket.timeout: return None
r = probe(b'NTSP')
ok = r is not None and len(r) == 128 and r[4:12] == b'DiscTest' and struct.unpack_from('<IIHHI', r, 0x44) == (0x10, 3, 1, 62197, 0x20F)
print('DISC_VALID', 'PASS' if ok else 'FAIL', r and len(r))
print('DISC_IGNORE_128B_REPLY', 'PASS' if probe(bytes(r or b'NTSP' + bytes(124))) is None else 'FAIL')
PY
kill $SH 2>/dev/null; sudo ip link del vt0 2>/dev/null; sudo ip netns del ntsptest 2>/dev/null; rm -rf "$T"

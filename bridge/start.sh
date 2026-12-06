#!/bin/sh
# iReTune: PulseAudio user session + null sink, then the bridge.
# PulseAudio (user mode, no default.pa -> no suspend-on-idle) with a single 44.1 kHz stereo null sink "onkyo".
# Soloist plays into it; bridge.py records onkyo.monitor with parec.
set -e
mkdir -p -m 700 "$XDG_RUNTIME_DIR"
pulseaudio --daemonize=yes -n --exit-idle-time=-1 --disallow-exit --log-target=stderr \
  --load="module-native-protocol-unix auth-anonymous=1" \
  --load="module-null-sink sink_name=onkyo rate=44100 channels=2 format=s16le sink_properties=device.description=Onkyo" \
  --load="module-always-sink"
for i in 1 2 3 4 5 6 7 8 9 10; do pactl info >/dev/null 2>&1 && break; sleep 0.5; done
pactl set-default-sink onkyo
pactl list short sinks
exec python3 /app/bridge.py

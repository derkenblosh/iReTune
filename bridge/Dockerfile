# iReTune bridge (Spotify Connect for Onkyo Net-Tune receivers, TX-NR801 tested):
# Spotify Soloist (official headless Connect player) -> PulseAudio null sink "onkyo" -> parec monitor
# -> paced PCM -> LAME MP3 320 CBR -> ring buffer -> NTSP (Net-Tune) server.
# The Soloist binary is NOT baked in: bridge.py downloads the official build into /data/bin at start
# (and re-downloads before the 90-day build expiry / on exit code 10). Do not redistribute Soloist binaries.
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-websockets ffmpeg pulseaudio pulseaudio-utils libpulse0 libatomic1 \
      ca-certificates tini \
 && rm -rf /var/lib/apt/lists/* \
 && useradd -u 1000 -m -s /bin/sh bridge
WORKDIR /app
COPY bridge.py start.sh /app/
RUN chmod +x /app/start.sh
ENV PYTHONUNBUFFERED=1 HOME=/home/bridge XDG_RUNTIME_DIR=/tmp/xdg PULSE_SINK=onkyo
USER 1000:1000
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/app/start.sh"]

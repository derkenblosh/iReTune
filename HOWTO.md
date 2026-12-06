# HOWTO: iReTune — Spotify for Onkyo Net-Tune receivers (TX-NR801 tested)

No-IR-blaster build, v0.1.0-beta.

Time needed: about 30 minutes. You need: the receiver on your LAN (wired), a Linux machine with Docker (always on),
a Windows PC on the same LAN (always on while you listen), a Spotify **Premium** account to generate a Soloist API key,
and the Spotify app on your phone.

Contents: [Before you start](#before-you-start) · [1. Bridge](#1-docker-host-the-bridge) · [2. Front](#2-windows-pc-the-ntsp-front) ·
[3. Receiver](#3-receiver-setup) · [4. First play](#4-first-play) · [Standby and the Radio tip](#standby-and-the-radio-tip) ·
[Network notes](#network-notes) · [Tunables](#tunables) · [Updating](#updating) · [Troubleshooting](#troubleshooting) · [Known limitations](#known-limitations)

Placeholders used below: `<receiver-ip>`, `<docker-host-ip>`, `<pc-ip>`: replace with your own addresses.

## Before you start

- **One NTSP server only.** If you ever ran Onkyo's Net-Tune Central (or another NTSP server) on your network, stop it.
- Give the receiver and the Docker host **static DHCP leases** so addresses do not change.
- **Never stop the front while the receiver is connected** unless you accept a receiver power cycle (see
  [Troubleshooting](#receiver-stuck-on-connecting--err2-after-restarting-the-front)). Logic changes do not need a restart.
- Put the receiver in standby, or on another input, before you restart the front.

## 1. Docker host: the bridge

```bash
git clone <this repo> && cd <repo>/bridge
cp soloist.env.example soloist.env && chmod 600 soloist.env     # then edit: SOLOIST_API_KEY=<your own key>
cp .env.example .env                                            # defaults are fine; NTSP_ENABLE=0
docker compose up -d --build
docker logs -f iretune-bridge
```

Get your Soloist key from Spotify for Developers (Soloist API key; the generating account needs Premium). It is personal:
do not share, publish or commit it. `soloist.env` is gitignored and dockerignored.

On first start the container downloads the official Soloist build from Spotify into `./data/bin` (never baked into the image).
Builds expire after 90 days; the bridge re-downloads when the build is older than 75 days, on exit code 10, or when you
`curl http://<docker-host-ip>:8097/update-soloist`.

The container uses **host networking** (Spotify Connect discovery uses mDNS). Check it is up:

```bash
curl http://<docker-host-ip>:8097/status
```

Under `"soloist"` you should see a `version` and `"ws": true`. `logged_in` stays false until you pick the device in the Spotify app (step 4).
Pairing is stored in `./data/soloist`; keep that folder.

**Security:** the status/control port (8097) has no authentication (pause/skip/stream). Keep it on your LAN; set
`STATUS_BIND=<docker-host-ip>` in `bridge/.env` to bind a single interface, and do not port-forward it.

## 2. Windows PC: the NTSP front

1. Install Python 3 from python.org (tick "Add python.exe to PATH"). Tested with 3.13/3.14; no extra packages needed.
2. Copy the `front` folder somewhere permanent, e.g. `C:\onkyo\front`.
3. `copy .env.example .env` and set `BACKEND=http://<docker-host-ip>:8097`. Optionally set `FRONT_NAME` (default is the PC's hostname; it is the name the receiver shows).
4. Allow the receiver in: open an **elevated** PowerShell and run `front\windows\open-firewall.ps1` (TCP 60096-60097, UDP 60096, Private profile). Make sure your network is set to **Private** in Windows.
5. Start it: `front\windows\start-front.ps1`. It checks Python, compiles the files, starts the front hidden and confirms it is listening.
   Status: <http://127.0.0.1:8099/status>. Log: `front\ntsp_front.log`.
6. To start it at logon, create a Task Scheduler task that runs `powershell -ExecutionPolicy Bypass -File C:\onkyo\front\windows\start-front.ps1` at logon.

Linux/macOS: `python3 front/ntsp_shell.py` should run (the smoke test does), but only Windows is tested against a real receiver.

## 3. Receiver setup

On the TX-NR801 (check your manual's Net-Tune/client section; menu wording may differ slightly):

- Wire it to the LAN. Note its IP in your router.
- In the receiver's network/Net-Tune client settings, the **NTSP port must be 60096** (the default).
- Select the **NET AUDIO** input and choose the Net-Tune server (music server) list. Your PC (the `FRONT_NAME`) should appear within a few seconds.
  In the front log you will see `discovery from <receiver-ip> -> replied` and then `CMND connect`.

## 4. First play

1. Open the Spotify app (same Wi-Fi/LAN as the Docker host), tap the device picker and choose **"Onkyo TX-NR801"**
   (`SPOTIFY_NAME`). The first time, Soloist logs in through Spotify Connect and stores the session.
2. Press play. The front sends a "play" request to the receiver; it selects the stream, buffers about 2 s and plays.
   The display shows **"Admin: <title>/<artist>"**. The "Admin:" prefix is added by the receiver's firmware to any server-started play and cannot be changed.
3. Change track, pause, resume: the display text updates (each update makes the receiver re-read the song; there can be a brief gap).

Control playback from the Spotify app, or from the bridge HTTP endpoints: `/pause`, `/play_spotify`, `/skip_next`, `/skip_prev`, `/activate_play`.
The receiver's own play, skip and pause buttons are not mapped to Spotify in this build (the front never saw a next/prev/pause opcode from the receiver; skip and pause events in testing always originated in Spotify, after which the front only refreshed the display).

## Standby and the Radio tip

The receiver's network chip is fragile around standby:

- If you put the receiver in **standby while it is streaming from the Net-Tune server input, the network module can hang**; only a
  full power cycle recovers it.
- **Tip: before standby, switch NET AUDIO to "Radio"** (the internet-radio/iRadio side of NET AUDIO, not the music server). Then standby, and
  when you power on later it re-logs in on its own, Spotify resumes automatically, and the display text is refreshed.
- What you will see after power-on: a soft fade-in (about 1.8 s), then about 5 s later the display swaps from "1.Genres" to the song, which causes a ~0.8 s
  gap that is masked: sound cuts to silence, stays quiet ~2 s, then fades up. Nothing to do.
- The front cannot tell "Radio" from a normal login, so this extra refresh happens on any reconnect after standby.
- The front pauses Spotify if the receiver stops reading while playing (standby or input change) and resumes it when the receiver logs in again.

## Network notes

- **10 Mbps half duplex is normal.** The TX-NR801's built-in Ethernet is 10BASE-T; many switches report the port as 10 Mbps half duplex.
  The stream is only about 40 KB/s (320 kbps), so this is plenty. Leave the switch port on auto-negotiation.
- **Same subnet.** Discovery is a UDP broadcast of the 4 bytes `NTSP` to port 60096. The front PC must be on the receiver's layer-2 network (no routing, no VLAN split). Wi-Fi is fine for the PC; wired is better.
- **Ports.** Front PC inbound: TCP 60096 (CMND), TCP 60097 (PUSH), UDP 60096 (discovery). Docker host: TCP 8097 from the front PC;
  mDNS/UDP 5353 and Soloist's Connect port from phones (host networking handles this). Soloist's WebSocket (57100) is bound to 127.0.0.1 inside the host namespace.
- **Windows Mobile Hotspot / Internet Connection Sharing pitfall.** If Mobile Hotspot/ICS is on, Windows adds an adapter
  (usually 192.168.137.1) and the front can see its own 128-byte discovery reply as a "probe" and answer it forever
  (a runaway self-reply loop). The front now ignores probes from the PC's own addresses and from 192.168.137.x / 169.254.x, but the safest fix is to turn
  Mobile Hotspot/ICS off. If the receiver is not found, temporarily disable extra adapters (VPNs, VMware/Hyper-V virtual switches) to test.
- **Docker NAT does not matter for the bridge**: it runs on the host network.

## Tunables

Set in `front/.env` (restart-free for logic: edit `ntsp_logic.py` or restart only when you change shell variables such as ports/name).
Defaults are the shipped values.

| Variable | Default | Meaning |
|---|---|---|
| `BACKEND` | `http://127.0.0.1:8097` | Bridge status/stream URL. **Set this.** |
| `FRONT_NAME` | PC hostname | Server name shown on the receiver |
| `FRONT_CMND` / `FRONT_PUSH` | 60096 / 60097 | NTSP ports (CMND must match the receiver's NTSP Port setting) |
| `FRONT_UDP` | 1 | Answer discovery broadcasts |
| `FRONT_STATUS_PORT` | 8099 | Local status/reload port (127.0.0.1 only) |
| `PLAY_ON_LOGIN` | auto | `auto`: push play on login if Spotify is playing; `always`; `never` |
| `AUTO_RESUME` | 1 | After a bridge restart that left Spotify paused/inactive, activate and play |
| `STANDBY_PAUSE_SEC` | 8 | Receiver stopped reading while playing for this long -> pause Spotify (0 = off) |
| `PREBUF_SEC` | 2.0 | Audio the receiver gets as a head start |
| `SONG_ID` | 2 | Play-push song id (2 avoids a "No Track" flash on the display) |
| `TITLE_FMT` / `ARTIST_FMT` / `PAUSE_FMT` | `{title}` / `{artist}` / `{title} (paused)` | Display text templates |
| `DISPLAY_PUSH` / `PAUSE_PUSH` | 1 / 1 | Refresh display on track change / pause |
| `PUSH_MIN_GAP` | 4 | Minimum seconds between display refresh pushes |
| `FADE_ENABLE` | 1 | Master switch for both fades |
| `FADE_IN_S` | 1.8 | Fade-in length after a reconnect, applied where the receiver actually starts playing |
| `FADE_DOWN_S` | 0 | Redraw: 0 = cut straight to silence (no ramp down) |
| `FADE_HOLD_BEFORE_S` | 0.35 | Silence before the expected gap |
| `FADE_HOLD_AFTER_S` | 1.70 | Silence after the expected gap |
| `FADE_UP_S` | 0.4 | Fade-up after the quiet window |
| `FADE_DROP_OFFSET_BYTES` | -146000 | Where the gap lands relative to the receiver's read pointer at push time (40000 B = 1 s of audio). More negative = silence placed earlier in the stream |

Bridge (`bridge/.env` / compose): `SPOTIFY_NAME`, `NTSP_ENABLE` (0), `STATUS_BIND`, `STATUS_PORT` (8097), `SOLOIST_MAX_AGE_DAYS` (75), `INITIAL_VOLUME` (100), `MP3_BITRATE` (320k), `PLAY_ON_LOGIN`, `PREBUF_SEC`, `TZ`.

**Re-tuning the quiet window.** The receiver's buffer depth varies a little per reconnect (about 2.9-4.2 s measured). If after standby you hear the gap *before* the silence,
make `FADE_DROP_OFFSET_BYTES` less negative; if the silence comes before the gap and the music returns early, make it more negative; if you hear the gap after the fade-up, raise `FADE_HOLD_AFTER_S`.
Test hooks on the front status port: `/postsim` (act as if the receiver just reported "playing" after standby) and `/calib?show=1`.

## Updating

- **Front logic** (`ntsp_logic.py`): replace the file. It is reloaded within ~2 s (or `curl http://127.0.0.1:8099/reload`) after a compile and self-test; a bad file is rejected and the old one keeps running. Check `http://127.0.0.1:8099/status` -> `shell.logic`.
- **Front shell** (`ntsp_shell.py`): needs a restart (drops the receiver session). Do it with the receiver in standby: `start-front.ps1 -Restart`.
- **Bridge**: `git pull && docker compose up -d --build`. The front reconnects to it and, with `AUTO_RESUME=1`, Spotify resumes.

## Troubleshooting

Logs: `docker logs iretune-bridge`, `front\ntsp_front.log`, status pages `:8097/status` and `127.0.0.1:8099/status`.

### The receiver does not list my PC
- Same subnet? Windows network profile **Private**? Ran `open-firewall.ps1`? Another NTSP server (Net-Tune Central) running anywhere?
- Is the front up (`netstat -ano | findstr 6009`) and does the log show `discovery from <receiver-ip>`? If there is no discovery line, the broadcast is not arriving (Wi-Fi client isolation, VLANs, a VPN/virtual adapter grabbing the route).
- Receiver NTSP Port = 60096?
- Mobile Hotspot/ICS on? See [Network notes](#network-notes).

### Spotify does not show "Onkyo TX-NR801"
- Bridge host must be on the same network as your phone; mDNS must pass (no client isolation, multicast not blocked).
- `docker logs iretune-bridge`: is Soloist starting, is the API key set (the log prints `--api-key <SOLOIST_API_KEY>`, never the key)? Expired build -> `curl .../update-soloist`.
- Premium needed to create the key; Soloist always needs the key at start-up.

### Spotify plays but the receiver is silent / stays on "Connecting..."
- `127.0.0.1:8099/status`: `receiver.connected` true? `source.stream_connected` true (front can reach `BACKEND`)? Firewall on the Docker host for 8097?
- If the front lost the bridge it feeds MP3 silence and keeps the receiver session; audio returns when the bridge is back.

### Display says `Admin: ERR1/...`
The receiver only decodes MP3 here. The bridge always produces MP3 320k; ERR1 means something else (e.g. a WAV test track) was selected. Replay from Spotify.

### Receiver stuck on "Connecting..." / `ERR2` after restarting the front
If the NTSP server is killed mid-session the receiver does **not** rediscover it: NET AUDIO toggling or pulling the cable did not help in testing; the display loops
"Connecting..." then "ERR2" and it sends no discovery. A **full power cycle** (AC unplug) fixed it, and the LAN module needed ~6 minutes before it answered ping/discovery. So: avoid restarting the front while connected; prefer hot reload.

### "No Track" or "1.Genres" on the display
"1.Genres" is the NET AUDIO > Radio menu, replaced by the song a few seconds after reconnect (one masked gap). "No Track" flashes if `SONG_ID` is set to 1; keep 2.

### Hear a dropout after standby anyway
Re-tune as described under [Tunables](#tunables). A one-off drop within ~5 s of power-on is the display refresh.

### Safety
The front refuses NTSP opcodes 0x300-0x3ff (the firmware-update range) whatever the logic says. Do not remove that guard: nothing here needs it, and a bad firmware command could damage the receiver.

## Known limitations

- Tested on a single TX-NR801 (firmware as shipped), Windows front, Linux Docker bridge. Everything else is untested.
- The receiver's play, skip and pause buttons are not mapped to Spotify; use the Spotify app (or the bridge HTTP endpoints). Input/power switching needs a remote or an IR blaster (planned as a separate build).
- Standby must be done while on NET AUDIO > Radio for automatic recovery.
- The bridge also contains a built-in NTSP server (`NTSP_ENABLE=1`), but in testing the receiver found a Windows front and never connected to the in-container server (cause unresolved), so it is experimental.
- One receiver, one Spotify device, one stream (all Spotify users share the same Connect device).
- Audio is re-encoded to MP3 320k (the receiver's supported format), so it is not bit-perfect or gapless.
- The unauthenticated HTTP control ports must stay on your LAN.

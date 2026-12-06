# Behaviour notes (what we learned about the TX-NR801 and NTSP)

These are field notes from live testing on one TX-NR801, not an official specification. Confidence is as observed.

## Provenance

The receiver speaks "NTSP" (Net-Tune), originally served by Onkyo's Net-Tune Central software. The behaviour implemented
here was worked out for interoperability from live packet captures of a TX-NR801 talking to that original server and to
this project, plus public Onkyo documentation of the ports (Onkyo firewall FAQ: Net-Tune CMND 60096, PUSH 60097), and
analysis of the vendor's Windows software for interoperability. **No Onkyo binaries, firmware, installers or capture files are
included in this repository.** Onkyo's EULA for that software restricts reverse engineering; this is a personal interoperability
project: check the rules in your jurisdiction before relying on or redistributing it.

## Transport

| Purpose | Proto | Port | Notes |
|---|---|---|---|
| Discovery | UDP | 60096 | receiver broadcasts the 4 bytes `NTSP`; the server answers with a 128-byte unicast reply (name, push port, MAC-like id) |
| Commands (CMND) | TCP | 60096 | receiver connects to the server; login, list, info, select, read |
| Push (PUSH) | TCP | 60097 | server -> receiver requests; keepalive frame every 60 s |

Frames: `NTSP` + 5 little-endian u32 (version, header length 0x18, payload length, sequence, kind) + payload.

## Playback model

- The server offers ONE track ("Spotify") of a huge fake size, served from a live MP3 ring buffer (MP3 only; WAV test files gave `ERR1`).
- A "play" is a server-initiated request (SRQ type 0x12 on PUSH). The receiver then does list -> info -> select -> reads. It pulls in real time (~40 KB/s for 320 kbps, 4 KB reads), with about 3-4 s of read-ahead.
- Firmware labels any server-initiated play "Admin: <title>/<artist>". The text cannot be changed from the server.
- The display only redraws after a play push, and the push makes the receiver re-select, which causes ~0.7-0.8 s of silence. There is no text-only refresh.
- Song id 2 (not 1) avoids a "No Track" flash on re-push.

## Standby

- Standby while streaming from the music-server input hangs the network module; recovery needs a power cycle (the LAN module takes ~6 min to answer again).
- Selecting NET AUDIO > Radio before standby: standby -> power on recovers by itself (re-login, then we resume Spotify).
- Killing the NTSP server mid-session: the receiver does not rediscover (loops "Connecting..." -> "ERR2"), needs a full power cycle.

## Fades

Audio is MP3 320k CBR with no bit reservoir, so each frame is self-contained. Gain is changed by lowering the 8-bit `global_gain`
field in each granule/channel side-info block (1 step = 1.5 dB) in the frames of the ring buffer **at serve time** (reads block at the live edge,
so frames exist only once the read wait ends). Bit-exact outside the ramps (checked by decoding with ffmpeg).

1. Start fade-in: first select after any login. The receiver burst-reads the prebuffer and starts near the live edge, so the ramp is applied at the live edge, prebuffer held silent.
2. Redraw notch: timed from the receiver's read pointer at push time plus `FADE_DROP_OFFSET_BYTES` (-146000 B measured after standby; -116000 to -167000 seen across tests). Instant mute, silent hold, fade-up; the re-select restarts inside the silent hold so an early re-select stays quiet. If both overlap, the notch wins.

## Misc

- Firmware opcode range 0x300-0x3ff is refused by the shell. Never send it.
- Discovery self-reply loop: our 128-byte reply also starts with `NTSP`; only an exact 4-byte probe from a non-local address is answered.

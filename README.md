# iReTune

Spotify for Onkyo Net-Tune receivers (TX-NR801 tested).

Licensed under GPL-3.0. See [LICENSE](LICENSE) and [ADDITIONAL-TERMS.md](ADDITIONAL-TERMS.md).

> iReTune originally created by derkenblosh — https://github.com/derkenblosh/iReTune — Support: https://ko-fi.com/derkenblosh

Play **Spotify** through an old **Onkyo TX-NR801** (2005, Net-Tune era) over the network. Pick the receiver as a device in
the Spotify app and the music comes out of the amp, with the song title and artist on the receiver's display.

> **Status: v0.1.0-beta.** Developed and tested on one TX-NR801 only. Other Net-Tune-era Onkyo/Integra receivers that use
> the same "NTSP" protocol (ports 60096/60097) will *probably* work, but nobody has tried. Expect rough edges.
>
> **This is the "no-IR-blaster" build.** You select NET AUDIO on the receiver yourself (front panel or the receiver's own
> remote). A variant that also switches the receiver's input/power with an IR blaster is planned separately and will not
> be required for this build.

Not affiliated with or endorsed by Onkyo or Spotify. "Onkyo", "Net-Tune" and "Spotify" are trademarks of their owners and
are used here only to say what this works with. Personal, non-commercial use.

## What it does

- **Spotify Connect playback**: shows up in the Spotify app as a device (default name "Onkyo TX-NR801"); needs a Spotify
  Premium account to set up Soloist (see [Licensing notes](#licensing-notes)); once running, anyone on your account can cast to it.
- **Now-playing text**: title/artist on the receiver display, updated on track change and pause/resume.
- **Control from the Spotify app** (or the bridge's HTTP endpoints: `/pause`, `/play_spotify`, `/skip_next`, `/skip_prev`).
  Play, pause, and skip from the receiver or its remote are coming in a future release and will be optional.
- **Auto-resume**: if the bridge restarts, or the receiver comes back after standby, Spotify is re-activated and playback resumes.
  Automatic reconnect after standby or a power cycle is only partly working right now; the simple workaround is to use the
  receiver's **iRadio** function (NET AUDIO > Radio) — leave or switch it there, and it reconnects and resumes (see
  [HOWTO](HOWTO.md#standby-and-the-radio-tip)).
- **Fade-in and masked redraw**: after a reconnect the audio fades in softly, and the one unavoidable ~0.8 s audio gap the
  display refresh causes (the receiver re-reads the song) is hidden behind a short quiet window plus a fade-up. Done by
  lowering the MP3 gain inside the stream, never by touching Spotify's or the receiver's volume.
- **Hot-reloadable logic**: the protocol behaviour lives in `front/ntsp_logic.py`; edit it and it is reloaded without
  dropping the receiver's session (with compile + self-test + automatic rollback on error).

## Roadmap

- Play, pause, and skip from the receiver or its remote, in a future release and optional (you can keep using the Spotify app).
- An IR-blaster variant, planned separately, for people who want the software to switch the receiver's input or power. This no-blaster build will stay available on its own.

## Known limitations

- Automatic reconnect after standby or a power cycle is only partly working. For now, use the receiver's **iRadio** function (NET AUDIO > Radio): leave or switch it there, and it reconnects and resumes.
- Play, pause, and skip from the receiver are not available yet; use the Spotify app. They're planned as an optional feature.
- Tested on one TX-NR801. Other Net-Tune-era Onkyo/Integra receivers will probably work, but nobody has tried.

## Is my receiver supported?

The [TX-NR801 is verified](COMPATIBILITY.md). Other Net-Tune-era Onkyo/Integra receivers that speak NTSP (ports 60096/60097) will probably work, but we need reports to say so.

After you've tried iReTune, run `front/windows/compat-check.ps1` (or `python front/compat_check.py`) and [open a compatibility report](https://github.com/derkenblosh/iReTune/issues/new?template=compatibility-report.yml). The helper prints a pasteable summary and strips addresses. A live snapshot is also at `http://127.0.0.1:8099/compat` while the front is running.

## Architecture

```mermaid
flowchart LR
  phone["Spotify app<br/>(phone / PC)"] -- "Spotify Connect<br/>(LAN, mDNS)" --> soloist
  subgraph dock["Docker host (Linux): iretune-bridge"]
    soloist["Spotify Soloist<br/>(official headless player)"] --> pulse["PulseAudio<br/>null sink"]
    pulse --> enc["pacer + ffmpeg<br/>MP3 320k CBR"]
    enc --> http["HTTP :8097<br/>/stream.mp3  /status"]
  end
  subgraph pc["Windows PC: NTSP front (python)"]
    shell["ntsp_shell.py<br/>sockets, session, keepalive,<br/>ring buffer"]
    logic["ntsp_logic.py<br/>(hot-reloaded)<br/>protocol, fades, resume"]
    shell --- logic
  end
  http -- "HTTP pull" --> shell
  shell -- "NTSP: UDP discovery 60096,<br/>TCP 60096 (CMND) + 60097 (PUSH)" --> rx["Onkyo TX-NR801<br/>(Net-Tune client)"]
  rx -. "reads MP3 over NTSP" .-> shell
```

Why two pieces? The Docker image does the Spotify/audio work. The "front" speaks NTSP to the receiver and keeps its
session alive; it is separate so its logic can be hot-reloaded without disconnecting the receiver. In testing the receiver
connected to a Windows PC running the front, but never connected to the same code running inside the Docker host
(cause unresolved), so the tested setup is: **bridge in Docker, front on a Windows PC on the receiver's LAN.**

## Quick start

1. **Docker host**: `cd bridge && cp soloist.env.example soloist.env` (put your own Soloist API key in it),
   `cp .env.example .env`, then `docker compose up -d --build`.
2. **Windows PC**: install Python 3, `cd front`, `copy .env.example .env`, set `BACKEND=http://<docker-host-ip>:8097`,
   run `windows\open-firewall.ps1` once (admin), then `windows\start-front.ps1`.
3. On the receiver choose **NET AUDIO**, find your PC in the server list, then open Spotify and cast to "Onkyo TX-NR801".

Full steps, network notes, tunables and troubleshooting: **[HOWTO.md](HOWTO.md)**. Behaviour notes: [docs/NOTES.md](docs/NOTES.md).

## Repository layout

| Path | What |
|---|---|
| `front/ntsp_shell.py` | Long-lived NTSP front: sockets, session, keepalive, discovery, ring buffer, hot reload |
| `front/ntsp_logic.py` | Hot-reloadable protocol logic, resume, fades (`logic-2026-12-06l`) |
| `front/windows/` | `start-front.ps1`, `stop-front.ps1`, `open-firewall.ps1` |
| `bridge/` | Docker image source: `bridge.py`, `Dockerfile`, `start.sh`, `docker-compose.yml`, env examples (`iretune-bridge`) |
| `COMPATIBILITY.md` | Reported receiver models |
| `front/compat_check.py` | Log summarizer for compatibility reports (`windows/compat-check.ps1` calls it) |
| `tests/` | Offline smoke test (mock bridge + fake receiver), optional discovery test |

## Tests

`tests/smoke_test.sh` runs the front against a mock bridge and a fake receiver (Linux/macOS, no root, ~75 s). It checks
discovery loop-guarding, hot reload (good, syntax error, failed self-test, file-watcher), session survival, and
auto-resume after a bridge restart.

## Support

If this saved your old receiver from the closet, you can buy me a coffee on Ko-fi: **<https://ko-fi.com/derkenblosh>**.
Entirely optional, and thank you.

The same line is the author attribution that [ADDITIONAL-TERMS.md](ADDITIONAL-TERMS.md) asks downstream versions to keep
(in source headers, this README, and any About/credits screen). It also appears on the bridge at `http://<bridge-host>:8097/`
and in the front's startup log.

## Licensing notes

- Licensed under **GPL-3.0**. See [LICENSE](LICENSE) (the unmodified GNU GPL v3 text) and [ADDITIONAL-TERMS.md](ADDITIONAL-TERMS.md)
  (Section 7(b) preservation of the author attribution above).
- **Spotify Soloist is not included and not redistributed.** The bridge downloads the official build from Spotify at start-up,
  using *your own* personal API key (Spotify Premium needed to generate it). Do not share your key or commit it.
  Using Soloist means you accept the Spotify Terms; check they fit your use. Soloist builds expire after 90 days; the bridge refreshes them.
- The image installs Debian's `ffmpeg` (LAME) and PulseAudio at build time on your machine; nothing is bundled here.
- No Onkyo software, firmware or captures are included. See *Provenance* in [docs/NOTES.md](docs/NOTES.md).

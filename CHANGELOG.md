# Changelog

## v0.1.0-beta (2026-12-06)

First public beta of **iReTune** (Spotify for Onkyo Net-Tune receivers, TX-NR801 tested). No-IR-blaster build.

- NTSP front (`front/`): shell + hot-reloadable logic (`logic-2026-12-06l`), discovery with self-reply loop guard, session keepalive, MP3 ring buffer with silence filler during bridge outages, local status/reload API.
- Bridge (`bridge/`, container `iretune-bridge`): Spotify Soloist (downloaded at start, never bundled) -> PulseAudio null sink -> paced PCM -> ffmpeg/LAME MP3 320k CBR -> HTTP `/stream.mp3` + `/status`, auto-refresh of expiring Soloist builds, resume after restart.
- Spotify Connect playback to the receiver with title/artist on the display and updates on track change and pause/resume.
- Control from the Spotify app (or the bridge HTTP endpoints). Receiver transport buttons are not mapped in this build.
- Auto-resume after bridge restart and after receiver reconnect; pause Spotify when the receiver goes to standby / changes input.
- Standby recovery when the receiver is left on NET AUDIO > Radio, including a single display-refresh push.
- Post-reconnect fade-in (`FADE_IN_S`, 1.8 s) and masked display-redraw gap (instant mute, 2.05 s quiet window, 0.4 s fade-up) via MP3 `global_gain` edits at serve time.
- Windows launcher (`start-front.ps1`, `stop-front.ps1`, `open-firewall.ps1`), `.env` configuration, Docker compose example.
- Offline smoke test and optional discovery test.
- Licensed under GPL-3.0, with additional terms under Section 7(b) to preserve the author attribution (see ADDITIONAL-TERMS.md).
- Known: bridge's built-in NTSP server is experimental; IR-blaster variant planned separately.

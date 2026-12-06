# Changelog

## v0.1.0-beta (2026-12-06)

First public beta. No-IR-blaster build; tested on one Onkyo TX-NR801.

- NTSP front (`front/`): shell + hot-reloadable logic (`logic-2026-12-06l`), discovery with self-reply loop guard, session keepalive, MP3 ring buffer with silence filler during bridge outages, local status/reload API.
- Bridge (`bridge/`): Spotify Soloist (downloaded at start, never bundled) -> PulseAudio null sink -> paced PCM -> ffmpeg/LAME MP3 320k CBR -> HTTP `/stream.mp3` + `/status`, auto-refresh of expiring Soloist builds, resume after restart.
- Spotify Connect playback to the receiver with title/artist on the display and updates on track change and pause/resume.
- Auto-resume after bridge restart and after receiver reconnect; pause Spotify when the receiver goes to standby / changes input.
- Standby recovery when the receiver is left on NET AUDIO > Radio, including a single display-refresh push.
- Post-reconnect fade-in (`FADE_IN_S`, 1.8 s) and masked display-redraw gap (instant mute, 2.05 s quiet window, 0.4 s fade-up) via MP3 `global_gain` edits at serve time.
- Windows launcher (`start-front.ps1`, `stop-front.ps1`, `open-firewall.ps1`), `.env` configuration, Docker compose example.
- Offline smoke test and optional discovery test.
- Known: bridge's built-in NTSP server is experimental; receiver transport control is not implemented; IR-blaster variant planned separately.

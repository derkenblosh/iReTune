# iReTune compatibility

Which Net-Tune-era receivers people have tried with iReTune. The TX-NR801 is verified; everything else is waiting on reports.

If you try iReTune on your amp, run `front/windows/compat-check.ps1` (or `python front/compat_check.py`) after a short session and [open a compatibility report](https://github.com/derkenblosh/iReTune/issues/new?template=compatibility-report.yml). The helper prints a pasteable summary and strips IP addresses and MACs.

| Model | Firmware / Net-Tune version | Discovery | Login / connect | Playback | Track text | Standby recovery | iRadio workaround | Tester | Date | Notes |
|---|---|---|---|---|---|---|---|---|---|---|
| TX-NR801 | as shipped (circa 2005) | works | works | works | works | partial | works | derkenblosh | 2026-12-06 | No-IR-blaster build; Windows front + Docker bridge. Automatic reconnect after standby or a power cycle is only partly working; leave or switch the receiver to iRadio (NET AUDIO > Radio) and it reconnects and resumes. |

Ratings: **works** / **partial** / **no** / **untested**.

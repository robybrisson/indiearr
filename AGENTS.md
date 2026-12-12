# AGENTS.md — Indiearr

Instructions for AI install/coding agents working in this repository.

## What this is

Indiearr: arr-style monitor/grabber for indie/YouTube-native series
with no TMDB/TVDB entry. Registry of followed series playlists ->
yt-dlp sync -> H.264 <=1080p MP4 downloads -> generated NFOs/artwork
(lockdata=true) -> optional Jellyfin refresh + API verify.
Stdlib Python only; yt-dlp is an external binary (configurable path).
Read `DESIGN.md` for the full design and phase plan, `README.md` for
usage.

## Layout

- `indiearr/config.py` — config resolution (flag/env/./config.json/
  ~/.config/indiearr/config.json). Secrets from config/env only.
- `indiearr/registry.py` — JSON state: series + episode records.
  Series pin channel ID + video IDs, never title alone.
- `indiearr/mapping.py` — title cleaning, compilation/ignore
  classification, season/episode assignment. Numbering is stable:
  known video IDs keep their numbers across syncs.
- `indiearr/ytdlp.py` — subprocess wrapper (flat-playlist, metadata,
  download).
- `indiearr/nfo.py` — tvshow/episode NFO generation. Element
  structure mirrors hand-written library NFOs; lockdata=true always.
- `indiearr/jellyfin.py` — refresh + verify (LockData, ProviderIds,
  unnumbered-episode detection). Never log the API key.
- `indiearr/adopt.py` — match mapped episodes to files already in
  the library (SxxEyy in filename, partials excluded) so hand-added
  series can be adopted without re-downloading.
- `indiearr/cli.py` — `add` / `adopt [--dry-run]` /
  `sync [--dry-run]` / `list` / `status`. Sync adopts existing
  files instead of downloading over them.
- `tests/` — unittest; run `python3 -m unittest discover -s tests`.

## Install / run

Python 3.10+, yt-dlp on PATH. Copy `config.example.json` to
`config.json`, set `library_root` to the Jellyfin Shows folder.
`python3 -m indiearr add <playlist-url> --title "..."`, then
`sync --dry-run` before the first real `sync`. Schedule `sync`
(cron/systemd timer) for new-episode watching.

## Safety rails for agents

- Never commit `config.json`, state files, downloads, or any real
  LAN IP/hostname/home path/API key. Placeholders only
  (`192.168.1.100`, `/srv/...`) in docs and examples.
- Dry-run first on any new series; title/compilation heuristics can
  guess wrong — fix with `--ignore-pattern` / `--season-map`, don't
  hand-edit state unless necessary.
- Do not modify or delete existing library files. Indiearr writes
  new episode files/NFOs and `tvshow.nfo`/artwork only when missing.
- Keep it stdlib-only. New dependencies need a very good reason.
- Run the tests before committing.

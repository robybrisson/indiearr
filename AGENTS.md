# AGENTS.md — Indiearr

Rules for AI coding agents and automated reviewers (e.g. Greptile)
working in this repository. Reviewers: flag any change that breaks an
invariant below, weakens token/secret handling, or risks library or
registry data loss. Style-only nits are low priority.

## Purpose and architecture

Indiearr is an arr-style monitor/grabber for indie/YouTube-native
series with no TMDB/TVDB entry, so Seerr/Sonarr cannot find them and
Jellyfin misidentifies them. Flow: follow a creator playlist →
registry diff → yt-dlp download (H.264, ≤1080p, MP4) → generated
NFOs/artwork with `lockdata=true` → optional Jellyfin refresh +
API verify. A discovery harvester ranks candidates from public
indexes, and a stdlib HTTP API serves the Streamfin TV client
(Discover-row merging, `network=YouTube`, follow/play).

Stdlib Python only (3.10+), no dependencies. yt-dlp and ffmpeg are
external binaries, never imported. Only the yt-dlp path is
configurable through config; ffmpeg must be on PATH. Read
`DESIGN.md` for design/phases, `README.md` for usage; keep both in
sync when behaviour changes.

## Layout

- `indiearr/config.py` — config resolution (flag/env/`./config.json`/
  `~/.config/indiearr/config.json`). Secrets from config/env only.
- `indiearr/registry.py` — JSON state: followed series + episode
  records. Identity is pinned channel ID + video IDs, never title.
- `indiearr/mapping.py` — title cleaning, compilation/ignore
  classification, season/episode assignment. Numbering is stable.
- `indiearr/ytdlp.py` — subprocess wrapper (flat-playlist, metadata,
  download) and unavailable-vs-transient error classification.
- `indiearr/nfo.py` — tvshow/episode NFOs + artwork; `lockdata=true`
  always, structure mirrors hand-written library NFOs.
- `indiearr/jellyfin.py` — refresh + verify (LockData, no
  ProviderIds, unnumbered-episode detection). Never log the API key.
- `indiearr/adopt.py` — match episodes to files already in the
  library (SxxEyy in filename, partials excluded); sync adopts
  existing files instead of downloading over them.
- `indiearr/discovery/` — polite index harvesting (`http.py`:
  robots.txt, 1 req/s/host, TTL disk cache, identifiable UA;
  `sources.py` parsers; `model.py` title+creator dedupe;
  `ranking.py` transparent quality score + junk filters).
- `indiearr/api.py` — stdlib HTTP API (`/api/discover|series|
  episodes|follow|play|health`), optional `api_token` auth.
- `indiearr/stream.py` — HLS stream sessions (yt-dlp + ffmpeg, no
  re-encode) so Play works before the library download finishes.
- `indiearr/firstrun.py` + `static/setup.html` — `/setup` page and
  `indiearr daemon` (API + scheduled sync/harvest, PUID/PGID drop).
  Setup mode only when no config exists.
- `indiearr/cli.py` — `add` / `adopt` / `sync` / `list` / `status` /
  `harvest` / `discover` / `follow` / `serve` / `daemon`.
- `Dockerfile`, `.github/workflows/docker.yml` — image with yt-dlp,
  ffmpeg, deno; GHCR publish from `main`/tags, weekly rebuild.
- `tests/` — offline `unittest` suite with HTML fixtures.

## Invariants — never regress

1. **Identity**: a series pins its creator channel ID (majority
   uploader of the playlist, never the playlist owner — fan
   playlists exist) plus every video ID. Same-title impostor series
   stay separate; discovery dedupes by title+creator. Sync skips
   foreign-channel entries in a shared playlist. A channel page's
   tabs (Videos/Shorts/…) are never episodes; fall back to the
   channel uploads playlist.
2. **Numbering**: known video IDs keep their season/episode across
   syncs — never reshuffle. Release (playlist) order is episode
   order, even for prequels; `--reverse` handles newest-first
   playlists. Prologues/pilots → Season 00. Compilations
   ("Complete Season 1", marathons, movie cuts) are skipped, but a
   combined "Part 1" video is one episode. Per-series
   `--ignore-pattern` / `--ignore-video` / `--season-map` override
   heuristics (season-map wins). Fix heuristic misses with those
   options, not by hand-editing state.
3. **Unavailable episodes**: members-only / private / removed /
   age-gated videos are skipped, left **unrecorded** so a later
   sync retries them if they become public, and never block the
   rest of the sync. Transient/network errors are not "unavailable"
   and must fail loudly. One broken series must not block later
   series, but the run still reports failure at the end.
4. **Library safety**: never modify, overwrite, or delete existing
   library files. Adopt files already on disk; skip episodes with a
   partial download in progress; write `tvshow.nfo`/artwork only
   when missing. Save the registry after each episode so a crash
   loses nothing. Dry-run first on any new series.
5. **Format**: best MP4 ≤1080p, H.264 preferred over AV1 for TV
   direct-play; original audio first, then English, never an
   unfiltered (possibly dubbed) track ahead of them.
6. **Discovery**: harvest politely, always — never bypass
   robots.txt, the per-host rate limit, the disk cache, or the
   bounded detail-page caps. Ranking is a transparent quality score
   with a breakdown, never raw views alone. No auto-adding: a human
   picks what to follow.
7. **API/play**: candidates stay shaped for Discover-row merging
   with `network=YouTube`; no separate Indiearr section. Play of an
   undownloaded episode streams immediately while the library copy
   downloads in the background, and serving stream files must never
   wait on that download. Stream session IDs are unguessable
   (`secrets.token_urlsafe`) and only the playlist/segment filenames
   are served, with expiry — treat a session ID like a credential.
8. **Setup/auth**: first-run setup takes over only with no config.
   Once configured, `/setup` changes require a Jellyfin admin
   sign-in or the `api_token`; setup state responses never expose
   secret values; written `config.json` is mode 600.

## Security and public-repo rules

- This is a **public** repository. Never commit `config.json`, state
  files, downloads, real LAN IPs/hostnames, home paths, personal
  data, or any API key/token. Docs/examples use placeholders only
  (`192.168.1.100`, `/srv/...`).
- `jellyfin_api_key` and `api_token` come from config or env
  (`INDIEARR_JELLYFIN_API_KEY`, `INDIEARR_API_TOKEN`) only. Never
  log, echo, return in API/setup responses, or embed them in URLs
  or error messages. API auth is the `X-Indiearr-Token` header;
  do not weaken existing auth checks. (No-auth by default on the
  LAN API is a documented, intentional choice — flag changes that
  widen exposure, not the default itself.)
- Subprocesses (yt-dlp/ffmpeg) use argument lists, never a shell;
  validate video IDs, session IDs, and paths before use so API or
  playlist input cannot traverse out of the library/stream roots.
- Keep it stdlib-only. A new dependency needs a very good reason
  and explicit maintainer approval.

## Review focus

Prioritise, in order: (1) correctness bugs and regressions against
the invariants above, especially numbering, identity pinning, and
unavailable-vs-transient classification; (2) security — token/secret
handling, auth bypass, path traversal, shell injection, private
data leaking into the public repo; (3) data loss — overwriting
library files, corrupting/losing registry state, partial-download
handling; (4) concurrency — daemon/API/stream threads and locks
must not deadlock or block playback on downloads; (5) heuristic
changes (mapping, ranking, parsers) without fixture tests proving
the new behaviour. A behaviour change without a test is a finding.

## Tests

```sh
python3 -m unittest discover -s tests        # full suite (CI runs this)
python3 -m unittest tests.test_sync_unavailable   # one module
```

Tests are offline: no network, yt-dlp, ffmpeg, or Jellyfin — stub
subprocesses and use the fixtures in `tests/fixtures/`. Run the full
suite before committing; add a regression test for every bug fix,
named for the behaviour it pins (see `test_sync_unavailable.py`).

## Merge and deploy rules

- Work on a branch and open a PR; do not commit directly to `main`.
  Merging to `main` publishes the GHCR Docker image (`:latest`), so
  a merge is a release, not just a code change.
- **Ask Roby before routine uploading/pushing/merging/deploying.**
  He asked for ask-before-uploading on 2026-12-19 and widened it on
  2026-12-23 ("make sure everything is clean, and in GitHub"), but
  whether routine known pushes still need asking was never
  clarified — so ask, in one short question, unless the task itself
  explicitly authorizes the push/PR (as the 2026-12-25 change that
  added this section did). Do not invent a broader permission.
- Deploying to a live library/server or running a real (non-dry-run)
  sync against one needs explicit authorization for that target.

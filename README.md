# Indiearr

Indie series the databases missed, in your library like everything else.

A tier of genuinely good series now lives only on YouTube: AI series
(Planet 9, The Chronicles of Bone, Echo Hunter, Unanswered Oddities),
indie animation, web series. They have no TMDB/TVDB entry, so Seerr
can't find them, Sonarr can't monitor them, and Jellyfin misidentifies
them (Planet 9 became "Knights of Sidonia") unless someone hand-writes
NFO files and locks the metadata.

Indiearr does that dance automatically, in the arr pattern:
**follow a series playlist → sync new episodes → download → NFOs +
artwork → Jellyfin refresh + verify.**

Stdlib Python only, no dependencies. The one external tool is
[yt-dlp](https://github.com/yt-dlp/yt-dlp), invoked as a binary.

## Quick start (Docker)

```sh
docker run -d --name indiearr \
  -e PUID=1000 -e PGID=1000 \
  -v ./config/indiearr:/config \
  -v /srv/data:/data \
  -p 8904:8904 \
  --restart unless-stopped \
  ghcr.io/robybrisson/indiearr:latest
```

Then open `http://<server>:8904/setup`: pick the library folder (for
example `/data/media/youtube`), connect Jellyfin (paste an API key, or
sign in as an admin and Indiearr creates its own), and save. Add that
folder to Jellyfin as a **Shows** library.

The image (amd64 and arm64) includes yt-dlp, ffmpeg and deno, and is
rebuilt weekly so yt-dlp keeps up with YouTube. It runs
`indiearr daemon`: the HTTP API for the Moonfin fork, a sync of
followed series every `sync_interval_hours` (default 6) and a
discovery refresh every `harvest_interval_hours` (default 24). State
lives in `/config`. Follow series with the TV app, or from the
command line:

```sh
docker exec indiearr python -m indiearr add <playlist-url> --title "..."
docker exec indiearr python -m indiearr sync --dry-run
```

Running Streamarr too? Its
[docker-compose.example.yml](https://github.com/robybrisson/streamarr/blob/master/docker-compose.example.yml)
runs both next to Jellyfin and the *arr apps.

Once set up, changing settings at `/setup` needs a Jellyfin
administrator sign-in (or the `api_token`). An existing `config.json`
install is unaffected: setup only takes over when there is no config.

## How it works

1. **Registry** — a JSON state file of followed series. Each series
   pins its creator channel ID and every video ID seen, never title
   alone (same-name impostor series exist and indexes conflate them).
2. **Sync** — list the playlist (yt-dlp flat-playlist), diff against
   the registry, download missing episodes: best MP4 ≤1080p,
   H.264 preferred over AV1 for TV direct-play. Files land as
   `Title/Season 01/Title - S01E01.mp4`.
3. **Metadata** — `tvshow.nfo` + episode NFOs with `lockdata=true`,
   poster/fanart from thumbnails. This is what stops Jellyfin
   re-identifying the series against TMDB.
4. **Jellyfin** (optional) — trigger a library refresh and verify via
   API that episodes landed with correct numbering, LockData on, and
   no provider IDs.

Episode mapping rules learned from real series:

- Prologues/pilots → Season 00.
- Compilations ("Complete Season 1", marathons, movie cuts) are
  skipped; a combined "Part 1" video is one episode.
- Spin-offs excluded via per-series ignore patterns/video IDs.
- Release order = episode order, even when an episode is a prequel.
- Numbering never reshuffles: known video IDs keep their numbers.

Downloaded files contain no YouTube ads (ads are inserted by the
player, not baked into the video). Creator-read sponsor segments
that are part of the video itself remain.

## Install without Docker

Requires Python 3.10+ and yt-dlp on PATH.

```sh
git clone <this repo> indiearr
cd indiearr
cp config.example.json config.json   # edit library_root etc.
```

## Usage

```sh
# Follow a series (playlist URL from the creator's channel)
python3 -m indiearr add "https://www.youtube.com/playlist?list=PL..." \
    --title "Planet 9" --alias "Planet Nine" --genre "Science Fiction"

# Already have episodes in the library (added by hand)?
# Adopt them so sync never re-downloads what's owned.
python3 -m indiearr adopt --dry-run
python3 -m indiearr adopt

# See what a sync would grab, downloading nothing
python3 -m indiearr sync --dry-run

# Grab new episodes for everything followed
python3 -m indiearr sync

python3 -m indiearr list
python3 -m indiearr status
```

Creator playlists are often newest-first (Planet 9's is) — `add`
warns when episode numbers descend; use `--reverse` so numbering
follows release order. Other useful `add` options:
`--ignore-pattern REGEX` (spin-offs, repeatable),
`--ignore-video ID`, `--season-map 'REGEX=SEASON'` (e.g. `'special=0'`),
`--default-season N`, `--genre`, `--plot`, `--year`.

Run `sync` on a schedule (cron/systemd timer) and new episodes just
appear in Jellyfin's Next Up. Daily is plenty for most series.

## Discovery (v0.2)

No index of indie/AI series exposes a public API, but they publish
sitemaps and schema.org JSON-LD and their robots.txt welcomes AI
assistants. Indiearr harvests them politely (identifiable UA,
robots respected, 1 req/s/host, disk cache) and ranks candidates by
quality signals — source curation scores, cross-source presence,
episode depth, per-episode view consistency/retention, audience,
runtime sanity — never raw views alone, which ranks micro-drama
junk first. Every score ships with a breakdown (`--why`).

```sh
python3 -m indiearr harvest            # all indexes, bounded + cached
python3 -m indiearr discover --limit 20 --why
python3 -m indiearr discover --genre "Science Fiction" --json
python3 -m indiearr follow <candidate-id>   # register + dry-run proof
python3 -m indiearr serve              # HTTP API for front ends
```

Sources: aimoviectrl.com (curation scores, ~3.5k series in one
listing fetch), theaiflix.com (ranked top-50 series), rembox.app
(small hand-curated catalogue), glu.tv (per-video, grouped by
series title). Same title from different creators stays separate —
impostor series exist. Junk filters (micro-drama patterns,
single-episode wonders, sub-2-minute verticals) are configurable
via `discovery_thresholds`.

### HTTP API

`indiearr serve` (default `0.0.0.0:8904`, optional `api_token`
required as `X-Indiearr-Token` header):

- `GET /api/health`
- `GET /api/discover?limit=&genre=&source=&min_score=` — ranked
  candidates with genre/year/rating/popularity/poster, shaped so a
  front end (the Moonfin fork) can merge them into existing
  Discover/genre rows by metadata. No separate Indiearr section;
  the network is YouTube, which is where the one visible tile goes.
- `GET /api/series` — followed series + episode state
- `GET /api/series/<id>/episodes` — seasons/episodes (title,
  duration, thumbnail, video_id, downloaded state) for a followed
  series id or a discover candidate id, for title-page episode
  pickers. Candidates resolve playlist → channel uploads →
  known video URLs, cached 10 minutes. Alias:
  `GET /api/episodes?id=...`
- `POST /api/follow {"candidate_id": "..."}`
- `POST /api/play {"candidate_id": "...", "season": 1, "episode": 3}`
  or `{"candidate_id": "...", "video_id": "..."}` —
  download-first grab of that episode (follows first if needed),
  returns library path/status

## Config

`config.json` (see `config.example.json`): `library_root` (your
Jellyfin Shows folder), `ytdlp_path`, `format` (yt-dlp format
selector), `jellyfin_url` + `jellyfin_api_key` (optional; env vars
`INDIEARR_JELLYFIN_URL` / `INDIEARR_JELLYFIN_API_KEY` also work and
keep the key out of the file), `state_path`.

## Honest limits

- v0.2 adds discovery (index harvesting + ranking + HTTP API).
  The Moonfin fork row-merging that consumes the API is phase 3 —
  see `DESIGN.md`.
- Index harvesting depends on the indexes' current page structure
  (JSON-LD/listing markup). If a source redesigns, its harvester
  may return fewer candidates until updated; other sources are
  unaffected.
- Title cleaning and compilation detection are heuristics. Check the
  `add` summary and `sync --dry-run` output before the first real
  sync of a new series; use ignore patterns when it guesses wrong.
- Playlists only. A series scattered across a channel with no
  playlist needs one made (or a channel-uploads playlist URL).
- It fetches freely published episodes from the creator's own
  channel for your personal library. Respect creators: don't
  redistribute, and if a creator asks for removal, remove it.

## License

MIT — see `LICENSE`.

# Indiearr — design

Indie series the databases missed, in your library like everything else.

## Problem

A tier of genuinely good series now lives only on YouTube: AI series
(Planet 9, The Chronicles of Bone, Echo Hunter, Unanswered Oddities),
indie animation, web series. They have no TMDB/TVDB entry, so Seerr
can't find them, Sonarr can't monitor them, and Jellyfin misidentifies
them (Planet 9 became "Knights of Sidonia") unless someone hand-writes
NFO files and locks the metadata.

Discovery indexes for AI series already exist (Rembox, AIFLIX,
Kineograph, glu.tv). None of them connect to Jellyfin/Sonarr/Seerr.
Indiearr is that connection, in the arr pattern: discover, monitor,
grab, library.

## Scope

- Series published as episode videos on YouTube (playlists or a
  channel's episode uploads). AI-made, indie animation, live-action
  web series — the defining trait is "not in TMDB/TVDB", not the
  production method.
- Not a downloader for arbitrary YouTube content, not a Shorts tool,
  not a piracy tool: it fetches freely published episodes from the
  creator's own channel, the way Planet 9 was added by hand.

## Architecture (stdlib Python, no dependencies — like Streamarr)

```
indexes (Rembox/AIFLIX/Kineograph feeds)
        |  candidates + quality signals
        v
  indiearr core ---- registry (series you follow, episode state)
        |                 |
        |            yt-dlp: playlist check, download H.264 <=1080p
        v                 v
  NFO + artwork ----> library folder (Season 00/01, S01E01 naming)
        |
        v
  Jellyfin refresh + metadata lock (verify via API)
```

Components:

1. **Registry** — JSON/SQLite: followed series (title, creator,
   playlist/channel URL, season mapping rules, episode state:
   wanted/downloaded/ignored, video IDs seen).
2. **Sync** — for each followed series, list playlist entries
   (yt-dlp --flat-playlist), diff against registry, download missing
   episodes best MP4 <=1080p preferring H.264 over AV1 (TV
   direct-play), name `Title - S01E01.mp4`.
3. **Metadata** — generate tvshow.nfo + episode NFOs (title cleaned
   from video title, aired = upload date, plot from description,
   lockdata true) and poster/fanart from thumbnails. This is the
   piece that stops Jellyfin misidentifying everything.
4. **Jellyfin** — trigger Shows refresh, verify via API that the
   series/episodes landed with correct titles and LockData=true,
   ProviderIds empty. Handle the realtime-monitor race (file scanned
   before NFO lands -> "Season Unknown") by fixing via API.
5. **Discovery (phase 2)** — consume existing indexes as candidate
   feeds; rank by quality signals, not raw views:
   - per-episode view consistency (not one viral spike)
   - finished seasons / consistent cadence and episode length
   - creator track record (subscribers, prior series, press)
   - like/comment ratios where available
   Present candidates; human picks. No auto-adding junk.
6. **Front end (phase 3)** — a small web picker like Streamarr's,
   then Moonfin fork integration with NO separate Indiearr section:
   candidates merge into the existing Discover/genre rows by
   metadata (genre, year, rating, popularity/quality score) sorted
   alongside TMDB titles, with **Play** (download-first, then play)
   and **Add to library** (follow + grab the season) on the title
   page, same pattern as Streamarr. The one place Indiearr is
   visible as itself: a **YouTube tile in the Networks row**
   (Netflix / Disney+ / Prime / Apple TV+ / Hulu / HBO / YouTube),
   opening the Indiearr catalogue — because network is metadata,
   and YouTube is these series' network. Library items carry
   studio/network = YouTube in their NFOs for the same reason.
   Until then, followed series surface through the normal library
   rows (Continue Watching / Next Up / Recently Added / Shows).

## Episode mapping rules (learned from real series)

- Prologues/pilots before Season 1 -> Season 00 (Chronicles of Bone).
- Numbered episodes only; spin-offs (Tigg Talk etc.) excluded unless
  explicitly followed as their own series (Unanswered Oddities).
- Same-name impostor series exist and indexes conflate them
  (two different "Bounty Hunters") — registry pins creator/channel
  ID, never title alone.
- Compilations ("Complete Season 1") skipped when individual
  episodes exist; a combined "Part 1" video is one episode
  (Planet 9 S02E01).
- Release order = episode order, even when an episode is a prequel
  (Echo Hunter E02).

## Phases

- **v0.1 core**: registry + sync + NFO/artwork + Jellyfin verify.
  CLI: `indiearr add <playlist-url>`, `indiearr sync`, `indiearr list`.
  Prove it by re-adding Planet 9 + the four test series through it.
- **v0.2 indexes** (built 2026-12-12): harvesters for aimoviectrl
  (listing tiles + curation scores, detail enrichment for top 60),
  AIFLIX (ranked top-50 JSON-LD), Rembox (sitemap + TVSeries
  JSON-LD), glu.tv (per-video grouping). Kineograph has no live
  domain — skipped. Polite fetcher (robots, 1 req/s/host, TTL disk
  cache), dedupe by title+creator (impostors stay separate),
  transparent quality ranking with junk filters, CLI
  harvest/discover/follow, HTTP API (`indiearr serve`) shaped for
  Moonfin row-merging + YouTube Networks tile.
- **v0.3**: web picker; Moonfin row; scheduled sync (systemd timer).
- Publish like Streamarr: scrubbed, AGENTS.md, screenshots, MIT.

## Moonfin / playback notes (2026-12-12)

- **No Moonfin changes needed for v0.1/v0.2.** Indiearr series land
  in the Jellyfin Shows library, so they show up in Continue
  Watching / Next Up / Recently Added and the Shows nav like any
  other series. A Discover-row integration in the Moonfin fork is a
  phase-3 nicety, not a requirement.
- **Play on demand works, easier than Streamarr.** No swarm to wait
  for: an episode is a file on YouTube's CDN. Options in order of
  simplicity: (a) download-first — episodes are small and gigabit
  makes it seconds-to-a-minute, then play the local file and keep
  it as the library copy; (b) stream-through proxy — Indiearr
  resolves the direct media URL via yt-dlp and proxies it (raw
  YouTube URLs are IP-bound and expire, so never hand them to the
  TV directly), same .strm/range pattern as Streamarr. Download-
  first is the default; it doubles as the library grab.
- **Ads**: downloaded files contain no YouTube ads — ads are
  inserted by the YouTube player, they are not in the video file.
  Creator-read sponsor segments baked into the video itself remain,
  same as any download. No Premium needed.

## Open questions

- ~~Do the indexes expose APIs/feeds?~~ Answered 2026-12-12: no
  public APIs anywhere; sitemaps + JSON-LD + permissive robots.txt
  is the route, harvested politely with cache.
- Quality threshold defaults: what per-episode consistency counts
  as "realistically good"?
- Creator opt-out / takedown handling if it goes public.

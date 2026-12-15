"""HTTP API for the Moonfin fork (phase 3) and other front ends.

Stdlib http.server only. Candidates are shaped for row merging:
genre/year/rating/popularity/poster ride along so the fork can
interleave indie series into Discover/genre rows by metadata, with
Play (download-first) and Add to library on the title page — no
separate Indiearr section. The one place Indiearr is visible as
itself is the YouTube tile in Networks, fed by GET /api/discover.

Endpoints:
  GET  /api/health
  GET  /api/discover?limit=&genre=&source=&min_score=
  GET  /api/series                 followed + episode state
  GET  /api/series/<id>/episodes   seasons/episodes for a followed
                     series id OR a discover candidate id (alias:
                     GET /api/episodes?id=|candidate_id=|series_id=)
  POST /api/follow   {candidate_id}
  POST /api/play     {candidate_id | series_id, season?, episode?,
                      video_id?} download-first grab of that
                     episode (follows first if needed); returns
                     library path/status

No auth by default (LAN tool, like the arrs' local APIs); set
api_token in config to require an X-Indiearr-Token header.
"""

import copy
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import __version__
from .adopt import scan_library, scan_partials
from .discovery import CandidateStore, rank
from .discovery.model import normalize
from .mapping import looks_newest_first, map_entries
from .nfo import clean_plot, episode_nfo, save_artwork, tvshow_nfo, \
    write_if_missing
from .jellyfin import Jellyfin, JellyfinError
from .registry import Registry
from .stream import StreamError, StreamSessions
from .ytdlp import YtDlp, YtDlpError, dominant_channel


def candidate_view(cand):
    """Moonfin-mergeable shape: Seerr-like fields + Indiearr extras."""
    return {
        "id": cand.get("id"),
        "title": cand.get("title"),
        "creator": cand.get("creator"),
        "network": "YouTube",
        "genres": cand.get("genres") or [],
        "year": cand.get("year"),
        "rating": cand.get("score"),          # 0-100 quality score
        "popularity": cand.get("views"),      # total views if known
        "poster": cand.get("poster_url"),
        "plot": cand.get("plot"),
        "episode_count": cand.get("episode_count"),
        "season_count": cand.get("season_count"),
        "runtime_minutes": cand.get("runtime_minutes"),
        "status": cand.get("status"),
        "language": cand.get("language"),
        "followed": bool(cand.get("followed")),
        "sources": sorted((cand.get("sources") or {}).keys()),
        "score_breakdown": cand.get("score_breakdown"),
        "youtube": {
            "playlist": cand.get("youtube_playlist_url"),
            "channel": cand.get("youtube_channel_url"),
            "videos": cand.get("youtube_video_urls") or [],
        },
    }


def series_view(series):
    episodes = series.get("episodes") or {}
    return {
        "id": series.get("id"),
        "title": series.get("title"),
        "channel": series.get("channel_name"),
        "network": "YouTube",
        "genres": series.get("genres") or [],
        "year": series.get("year"),
        "episodes_downloaded": sum(
            1 for r in episodes.values()
            if r.get("state") == "downloaded"),
        "episodes": [
            {"season": r.get("season"), "episode": r.get("episode"),
             "title": r.get("title"), "state": r.get("state"),
             "file": r.get("file"), "aired": r.get("aired")}
            for _vid, r in sorted(
                episodes.items(),
                key=lambda kv: (kv[1].get("season") or 0,
                                kv[1].get("episode") or 0))],
    }


def mark_followed(candidates, registry):
    followed_titles = {normalize(s["title"]) for s in registry.series}
    followed_channels = {s.get("channel_id")
                         for s in registry.series if s.get("channel_id")}
    for cand in candidates:
        cand["followed"] = normalize(cand.get("title")) \
            in followed_titles
    return candidates


def video_id_from_url(url):
    m = re.search(r"(?:watch\?v=|youtu\.be/|embed/|shorts/)"
                  r"([\w-]{6,})", url or "")
    return m.group(1) if m else None


def episode_view(mapped, known=None):
    known = known or {}
    video_id = mapped.get("video_id")
    duration = mapped.get("duration")
    return {
        "season": mapped.get("season"),
        "episode": mapped.get("episode"),
        "title": mapped.get("title") or
        f"Episode {mapped.get('episode')}",
        "raw_title": mapped.get("raw_title"),
        "duration": duration,
        "duration_seconds": duration,
        "thumbnail": mapped.get("thumbnail") or (
            f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
            if video_id else None),
        "video_id": video_id,
        "state": known.get("state"),
        "downloaded": known.get("state") == "downloaded",
        "file": known.get("file"),
        "aired": known.get("aired"),
        "plot": known.get("plot"),
    }


def group_seasons(episodes):
    seasons = []
    for ep in episodes:
        if not seasons or seasons[-1]["season"] != ep["season"]:
            seasons.append({"season": ep["season"], "episodes": []})
        seasons[-1]["episodes"].append(ep)
    return seasons


class _StreamInstead(Exception):
    """Inside play(): the episode isn't downloaded and a stream was asked
    for. Raised out of the locked section so the stream starts without
    holding the service lock."""

    def __init__(self, series_title, target, label):
        super().__init__(label)
        self.series_title = series_title
        self.target = target
        self.label = label


class IndiearrService:
    """All API logic, transport-independent (unit-testable)."""

    # Playlist listings are cached in-process: opening a title page
    # (and then tapping Play) shouldn't re-hit YouTube each time.
    EPISODES_CACHE_TTL = 600  # seconds

    def __init__(self, config):
        self.config = config
        self._lock = threading.RLock()
        # Stream sessions get their own lock: a background library
        # download holds _lock for minutes, and a TV fetching the
        # playlist or a segment must never wait on it.
        self._streams_lock = threading.Lock()
        self._listing_cache = {}  # url -> (fetched_at, listing)

    def _registry(self):
        return Registry(self.config["state_path"])

    def _store(self):
        return CandidateStore(self.config["discovery_path"])

    def _ytdlp(self):
        return YtDlp(self.config["ytdlp_path"],
                     self.config.get("format"))

    def _jellyfin(self):
        return Jellyfin(self.config.get("jellyfin_url"),
                        self.config.get("jellyfin_api_key"))

    def _announce(self):
        """Ask Jellyfin to scan for a file Play just put in the library.

        The TV plays the library copy as soon as Jellyfin has it. Left to
        its own file watcher, Jellyfin notices a new file about a minute
        later, which is longer than the TV waits. Runs in the background
        so the reply isn't held; a failure only means the slower path."""
        jellyfin = self._jellyfin()
        if not jellyfin.configured:
            return None

        def run():
            try:
                jellyfin.refresh_library()
            except JellyfinError as exc:
                print(f"indiearr: Jellyfin refresh failed: {exc}",
                      flush=True)

        thread = threading.Thread(target=run, name="jellyfin-refresh",
                                  daemon=True)
        thread.start()
        return thread

    # -- reads ------------------------------------------------------
    def health(self):
        return {"ok": True, "version": __version__,
                "following": len(self._registry().series),
                "candidates": len(self._store().candidates)}

    def discover(self, limit=50, genre=None, source=None,
                 min_score=None):
        store = self._store()
        candidates = rank(list(store.candidates),
                          thresholds=self.config.get(
                              "discovery_thresholds"))
        mark_followed(candidates, self._registry())
        if genre:
            wanted = normalize(genre)
            candidates = [c for c in candidates
                          if wanted in {normalize(g)
                                        for g in c.get("genres")
                                        or []}]
        if source:
            candidates = [c for c in candidates
                          if source in (c.get("sources") or {})]
        if min_score is not None:
            candidates = [c for c in candidates
                          if (c.get("score") or 0) >= min_score]
        return {"candidates": [candidate_view(c)
                               for c in candidates[:limit]],
                "total": len(candidates),
                "harvested_at": store.data.get("harvested_at")}

    def series(self):
        return {"series": [series_view(s)
                           for s in self._registry().series]}

    def _listing(self, url, limit=None):
        """Cached flat-playlist listing (deep-copied out)."""
        key = (url, limit)
        now = time.time()
        hit = self._listing_cache.get(key)
        if hit and now - hit[0] < self.EPISODES_CACHE_TTL:
            return copy.deepcopy(hit[1])
        yt = self._ytdlp()
        try:
            listing = yt.playlist_entries(url, limit=limit)
        except TypeError:  # older/stub wrappers without limit
            listing = yt.playlist_entries(url)
        self._listing_cache[key] = (now, copy.deepcopy(listing))
        return listing

    def _candidate_entries(self, cand):
        """Resolve a candidate's episode entries, best source first:
        playlist -> channel uploads (title-filtered) -> the known
        video URLs. Returns (entries, resolution_dict). Channel
        uploads are newest-first on YouTube, so they are reversed
        back to release order after filtering."""
        playlist = cand.get("youtube_playlist_url")
        if playlist:
            return self._listing(playlist)["entries"], {
                "source": "playlist", "url": playlist}
        channel = cand.get("youtube_channel_url")
        warning = None
        if channel:
            uploads = channel.rstrip("/") + "/videos"
            try:
                entries = self._listing(uploads, limit=200)["entries"]
            except YtDlpError as exc:
                warning = f"channel uploads unavailable: {exc}"
                entries = []
            title_key = normalize(cand.get("title"))
            tokens = [t for t in title_key.split()
                      if len(t) >= 3 and t not in
                      ("the", "and", "season", "series")]
            def matches(entry_title):
                key = normalize(entry_title)
                if title_key and title_key in key:
                    return True
                # "Chronicles of Bone" vs "Bone Chapter One":
                # a distinctive title token in the upload title.
                words = set(key.split())
                return any(t in words for t in tokens
                           if len(t) >= 4)
            matched = [e for e in entries
                       if matches(e.get("title"))]
            if matched:
                return list(reversed(matched)), {
                    "source": "channel", "url": uploads,
                    "warning": warning}
            if entries and not warning:
                warning = ("no channel uploads matched the series "
                           "title")
        entries = []
        for url in cand.get("youtube_video_urls") or []:
            video_id = video_id_from_url(url)
            if video_id:
                entries.append({"id": video_id, "title": None,
                                "duration": (cand.get(
                                    "runtime_minutes") or 0) * 60
                                or None,
                                "thumbnail": None,
                                "channel_id": None,
                                "channel": cand.get("creator"),
                                "url": url})
        return entries, {"source": "videos", "url": None,
                         "warning": warning}

    def episodes(self, identifier):
        """Seasons/episodes for a followed series id or a discover
        candidate id — the title page episode picker. Candidates
        resolve their playlist/channel live (cached); followed
        series map against the registry so numbering/state match
        the library exactly."""
        if not identifier:
            raise ValueError("series/candidate id required")
        registry = self._registry()
        series = registry.find(identifier)
        cand = None
        if not series:
            cand = self._store().find(identifier)
            if cand:
                series = registry.find(cand["title"])
        if not series and not cand:
            raise KeyError(f"no series or candidate {identifier!r}")
        if series:
            entries = self._listing(
                series["playlist_url"])["entries"]
            pinned = series.get("channel_id")
            if pinned:
                entries = [e for e in entries
                           if not e.get("channel_id")
                           or e["channel_id"] == pinned]
            resolution = {"source": "playlist",
                          "url": series["playlist_url"]}
            mapping_series = series
            known = series.get("episodes") or {}
        else:
            entries, resolution = self._candidate_entries(cand)
            mapping_series = {
                "title": cand["title"], "aliases": [],
                "default_season": 1,
                "order": "reversed"
                if resolution["source"] == "playlist"
                and looks_newest_first(entries) else "playlist",
            }
            known = {}
        mapped = [m for m in map_entries(entries, mapping_series,
                                         known)
                  if m["kind"] == "episode"]
        mapped.sort(key=lambda m: (m["season"], m["episode"]))
        episodes = [episode_view(m, known.get(m["video_id"]))
                    for m in mapped]
        return {
            "id": series["id"] if series else cand["id"],
            "series_id": series["id"] if series else None,
            "candidate_id": cand["id"] if cand else None,
            "title": series["title"] if series else cand["title"],
            "followed": bool(series),
            "episode_count": len(episodes),
            "episode_count_expected":
                cand.get("episode_count") if cand else None,
            "seasons": group_seasons(episodes),
            "episodes": episodes,
            "resolution": resolution,
        }

    # -- writes -----------------------------------------------------
    def follow(self, candidate_id):
        """Register a candidate into the registry. Returns
        (series_view, created, dry_run_summary)."""
        with self._lock:
            store = self._store()
            cand = store.find(candidate_id)
            if not cand:
                raise KeyError(f"no candidate {candidate_id!r}; "
                               "run `indiearr harvest` first")
            entries, resolution = self._candidate_entries(cand)
            url = resolution.get("url") or \
                (cand.get("youtube_video_urls") or [None])[0]
            if not url or not entries:
                raise ValueError(
                    f"candidate {candidate_id!r} has no resolvable "
                    "YouTube playlist/channel/video episodes")
            channel_id, channel_name = dominant_channel(entries)
            # Channel-uploads follows keep only title-matching
            # uploads; newest-first playlists keep release order.
            ignore = None
            if resolution["source"] == "channel":
                tokens = [t for t in
                          normalize(cand["title"]).split()
                          if len(t) >= 4]
                if tokens:
                    ignore = [r"^(?!.*\b(?:" + "|".join(
                        re.escape(t) for t in tokens) + r")\b).*$"]
            order = "reversed" if resolution["source"] in (
                "playlist", "channel") and \
                looks_newest_first(entries) else "playlist"
            if resolution["source"] == "channel":
                # Uploads listing is newest-first; entries were
                # already reversed to release order, and sync
                # re-reads the uploads URL newest-first.
                order = "reversed"
            registry = self._registry()
            series, created = registry.add_series(
                title=cand["title"], playlist_url=url,
                channel_id=channel_id,
                channel_name=channel_name or cand.get("creator"),
                ignore_patterns=ignore, order=order,
                genres=cand.get("genres") or [],
                plot=cand.get("plot"), year=cand.get("year"))
            registry.save()
            # Channel entries arrive already in release order.
            mapping_series = dict(series)
            if resolution["source"] == "channel":
                mapping_series["order"] = "playlist"
            mapped = map_entries(entries, mapping_series,
                                 series.get("episodes"))
            eps = [m for m in mapped if m["kind"] == "episode"]
            summary = {"playlist_entries": len(entries),
                       "episodes_mapped": len(eps),
                       "skipped": len(mapped) - len(eps),
                       "follow_url": url,
                       "resolution": resolution}
            return series_view(series), created, summary

    def play(self, candidate_id=None, series_id=None, season=None,
             episode=None, video_id=None, stream=False):
        """Play an episode.

        Downloaded (or on disk): its library path, as before. Not
        downloaded and ``stream``: a live stream session starts at once
        (``status`` "streaming", ``stream_path`` the playlist to play)
        and the library copy downloads in the background, so the next
        Play gets the library copy. Without ``stream``: download first.
        """
        try:
            return self._play(candidate_id=candidate_id,
                              series_id=series_id, season=season,
                              episode=episode, video_id=video_id,
                              stream=stream)
        except _StreamInstead as want:
            return self._stream(want.series_title, want.target,
                                want.label)

    def _streams(self):
        root = self.config.get("stream_root") or os.path.join(
            os.path.dirname(os.path.abspath(self.config["state_path"])),
            "streams")
        with self._streams_lock:
            if getattr(self, "_stream_sessions", None) is None:
                self._stream_sessions = StreamSessions(
                    root, self.config["ytdlp_path"],
                    self.config.get("format"),
                    ffmpeg_path=self.config.get("ffmpeg_path") or "ffmpeg")
        return self._stream_sessions

    def _stream(self, series_title, target, label):
        sid = self._streams().start(target["video_id"])

        def download():
            try:
                self._play(series_id=series_title,
                           video_id=target["video_id"])
            except Exception as exc:  # noqa: BLE001 — stream still plays
                print(f"indiearr: background download of {series_title} "
                      f"{label} failed: {exc}", flush=True)

        threading.Thread(target=download, name="indiearr-download",
                         daemon=True).start()
        return {"status": "streaming", "series": series_title,
                "episode": label, "season": target["season"],
                "episode_number": target["episode"],
                "video_id": target["video_id"],
                "title": target["title"],
                "stream_path": f"/stream/{sid}/index.m3u8"}

    def stream_file(self, sid, name):
        return self._streams().file(sid, name)

    def _play(self, candidate_id=None, series_id=None, season=None,
              episode=None, video_id=None, stream=False):
        """Download-first: grab the requested (or first missing)
        episode into the library, return its path/status. Already
        downloaded episodes return immediately."""
        with self._lock:
            registry = self._registry()
            series = None
            if series_id:
                series = registry.find(series_id)
                if not series:
                    raise KeyError(f"no followed series {series_id!r}")
            elif candidate_id:
                store = self._store()
                cand = store.find(candidate_id)
                if not cand:
                    raise KeyError(f"no candidate {candidate_id!r}")
                series = registry.find(cand["title"])
                if not series:
                    self.follow(candidate_id)  # RLock: re-entrant
                    registry = self._registry()
                    series = registry.find(cand["title"])
            else:
                raise ValueError("candidate_id or series_id required")

            library_root = self.config.get("library_root")
            if not library_root:
                raise ValueError("library_root not configured")
            yt = self._ytdlp()
            entries = self._listing(series["playlist_url"])["entries"]
            pinned = series.get("channel_id")
            if pinned:
                entries = [e for e in entries
                           if not e.get("channel_id")
                           or e["channel_id"] == pinned]
            mapped = [m for m in map_entries(
                entries, series, series.get("episodes"))
                if m["kind"] == "episode"]
            if not mapped:
                raise ValueError("no episodes mapped for this series")
            if video_id:
                target = next((m for m in mapped
                               if m["video_id"] == video_id), None)
                if not target:
                    raise KeyError(
                        f"video {video_id!r} is not an episode of "
                        "this series")
            elif season is not None and episode is not None:
                season, episode = int(season), int(episode)
                target = next((m for m in mapped
                               if m["season"] == season
                               and m["episode"] == episode), None)
                if not target:
                    raise KeyError(
                        f"S{season:02d}E{episode:02d} not found")
            else:
                known = series.get("episodes") or {}
                target = next(
                    (m for m in mapped
                     if (known.get(m["video_id"]) or {}).get("state")
                     != "downloaded"), mapped[0])
            label = (f"S{target['season']:02d}"
                     f"E{target['episode']:02d}")
            rel = os.path.join(
                series["title"], f"Season {target['season']:02d}",
                f"{series['title']} - {label}.mp4")
            known = (series.get("episodes") or {}).get(
                target["video_id"]) or {}
            if known.get("state") == "downloaded":
                return {"status": "already_downloaded",
                        "series": series["title"], "episode": label,
                        "season": target["season"],
                        "episode_number": target["episode"],
                        "video_id": target["video_id"],
                        "title": target["title"],
                        "path": known.get("file") or rel}
            series_dir = os.path.join(library_root, series["title"])
            on_disk = scan_library(series_dir)
            existing = on_disk.get((target["season"],
                                    target["episode"]))
            if existing:
                Registry.record(series, target, "downloaded",
                                file=existing)
                registry.save()
                self._announce()
                return {"status": "adopted_existing",
                        "series": series["title"], "episode": label,
                        "season": target["season"],
                        "episode_number": target["episode"],
                        "video_id": target["video_id"],
                        "title": target["title"], "path": existing}
            if stream:
                # Not in the library yet: stream it now (a download
                # already under way keeps going).
                raise _StreamInstead(series["title"], target, label)
            if (target["season"], target["episode"]) in \
                    scan_partials(series_dir):
                return {"status": "download_in_progress",
                        "series": series["title"], "episode": label,
                        "season": target["season"],
                        "episode_number": target["episode"],
                        "video_id": target["video_id"],
                        "title": target["title"], "path": rel}
            meta = yt.video_metadata(target["video_id"])
            dest = os.path.join(library_root, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            yt.download(target["video_id"], dest)
            plot = clean_plot(meta.get("description"))
            with open(dest[:-4] + ".nfo", "w",
                      encoding="utf-8") as fh:
                fh.write(episode_nfo(target["title"],
                                     target["season"],
                                     target["episode"],
                                     aired=meta.get("aired"),
                                     plot=plot))
            write_if_missing(
                os.path.join(series_dir, "tvshow.nfo"),
                tvshow_nfo(series["title"],
                           plot=series.get("plot"),
                           year=series.get("year"),
                           genres=series.get("genres"),
                           studio=series.get("channel_name")))
            if meta.get("thumbnail"):
                save_artwork(series_dir, meta["thumbnail"])
            Registry.record(series, target, "downloaded", file=rel,
                            aired=meta.get("aired"), plot=plot)
            registry.save()
            self._announce()
            return {"status": "downloaded",
                    "series": series["title"], "episode": label,
                        "season": target["season"],
                        "episode_number": target["episode"],
                        "video_id": target["video_id"],
                    "title": target["title"], "path": rel}


def make_handler(service, token=None, setup_mode=False):
    from . import firstrun

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet by default
            pass

        def _send(self, status, payload):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self):
            return not token or \
                self.headers.get("X-Indiearr-Token") == token

        def _send_stream_file(self, path):
            parts = path.split("/")
            # /stream/<session id>/<file>: the session id is the access
            # check (a TV player can't send the API token).
            found = (service.stream_file(parts[2], parts[3])
                     if len(parts) == 4 else None)
            if not found:
                return self._send(404, {"error": "not found"})
            file_path, ctype = found
            with open(file_path, "rb") as fh:
                body = fh.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if urlparse(self.path).path.startswith("/stream/"):
                return self._send_stream_file(urlparse(self.path).path)
            if firstrun.handle(self, "GET", urlparse(self.path).path,
                               service.config, setup_mode):
                return
            if not self._authorized():
                return self._send(401, {"error": "bad token"})
            parsed = urlparse(self.path)
            query = {k: v[0] for k, v in
                     parse_qs(parsed.query).items()}
            try:
                if parsed.path == "/api/health":
                    return self._send(200, service.health())
                if parsed.path == "/api/discover":
                    return self._send(200, service.discover(
                        limit=int(query.get("limit", 50)),
                        genre=query.get("genre"),
                        source=query.get("source"),
                        min_score=float(query["min_score"])
                        if "min_score" in query else None))
                if parsed.path == "/api/series":
                    return self._send(200, service.series())
                m = re.match(r"^/api/series/(.+)/episodes$",
                             parsed.path)
                if m:
                    return self._send(200, service.episodes(
                        unquote(m.group(1))))
                if parsed.path == "/api/episodes":
                    return self._send(200, service.episodes(
                        query.get("id")
                        or query.get("candidate_id")
                        or query.get("series_id")))
                return self._send(404, {"error": "not found"})
            except KeyError as exc:
                return self._send(404, {"error": str(exc)})
            except (ValueError, YtDlpError, StreamError) as exc:
                return self._send(400, {"error": str(exc)})

        def do_POST(self):
            if firstrun.handle(self, "POST", urlparse(self.path).path,
                               service.config, setup_mode):
                return
            if not self._authorized():
                return self._send(401, {"error": "bad token"})
            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            try:
                payload = json.loads(
                    self.rfile.read(length) or b"{}")
            except ValueError:
                return self._send(400, {"error": "invalid JSON"})
            try:
                if parsed.path == "/api/follow":
                    view, created, summary = service.follow(
                        payload.get("candidate_id"))
                    return self._send(200, {"series": view,
                                            "created": created,
                                            "dry_run": summary})
                if parsed.path == "/api/play":
                    result = service.play(
                        candidate_id=payload.get("candidate_id"),
                        series_id=payload.get("series_id"),
                        season=payload.get("season"),
                        episode=payload.get("episode"),
                        video_id=payload.get("video_id"),
                        stream=bool(payload.get("stream")))
                    if result.get("stream_path"):
                        # The address the TV reached the API on.
                        host = (self.headers.get("Host") or
                                f"127.0.0.1:{self.server.server_address[1]}")
                        result["stream_url"] = (f"http://{host}"
                                                f"{result['stream_path']}")
                    return self._send(200, result)
                return self._send(404, {"error": "not found"})
            except KeyError as exc:
                return self._send(404, {"error": str(exc)})
            except (ValueError, YtDlpError, StreamError) as exc:
                return self._send(400, {"error": str(exc)})

    return Handler


def serve(config, bind=None, port=None, setup_mode=False):
    service = IndiearrService(config)
    server = ThreadingHTTPServer(
        (bind or config.get("api_bind") or "0.0.0.0",
         port or config.get("api_port") or 8904),
        make_handler(service, token=config.get("api_token"),
                     setup_mode=setup_mode))
    host, actual_port = server.server_address[:2]
    print(f"Indiearr API on http://{host}:{actual_port} "
          f"({'token required' if config.get('api_token') else 'no auth'})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0

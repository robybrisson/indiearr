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
  POST /api/follow   {candidate_id}
  POST /api/play     {candidate_id | series_id, season?, episode?}
                     download-first grab; returns library path/status

No auth by default (LAN tool, like the arrs' local APIs); set
api_token in config to require an X-Indiearr-Token header.
"""

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import __version__
from .adopt import scan_library, scan_partials
from .discovery import CandidateStore, rank
from .discovery.model import normalize
from .mapping import map_entries
from .nfo import clean_plot, episode_nfo, save_artwork, tvshow_nfo, \
    write_if_missing
from .registry import Registry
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


class IndiearrService:
    """All API logic, transport-independent (unit-testable)."""

    def __init__(self, config):
        self.config = config
        self._lock = threading.RLock()

    def _registry(self):
        return Registry(self.config["state_path"])

    def _store(self):
        return CandidateStore(self.config["discovery_path"])

    def _ytdlp(self):
        return YtDlp(self.config["ytdlp_path"],
                     self.config.get("format"))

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
            url = cand.get("youtube_playlist_url") \
                or cand.get("youtube_channel_url") \
                or (cand.get("youtube_video_urls") or [None])[0]
            if not url:
                raise ValueError(
                    f"candidate {candidate_id!r} has no YouTube "
                    "playlist/channel/video URL to follow")
            yt = self._ytdlp()
            listing = yt.playlist_entries(url)
            entries = listing["entries"]
            channel_id, channel_name = dominant_channel(entries)
            registry = self._registry()
            series, created = registry.add_series(
                title=cand["title"], playlist_url=url,
                channel_id=channel_id,
                channel_name=channel_name or cand.get("creator"),
                genres=cand.get("genres") or [],
                plot=cand.get("plot"), year=cand.get("year"))
            registry.save()
            mapped = map_entries(entries, series,
                                 series.get("episodes"))
            eps = [m for m in mapped if m["kind"] == "episode"]
            summary = {"playlist_entries": len(entries),
                       "episodes_mapped": len(eps),
                       "skipped": len(mapped) - len(eps),
                       "follow_url": url}
            return series_view(series), created, summary

    def play(self, candidate_id=None, series_id=None, season=None,
             episode=None):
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
            listing = yt.playlist_entries(series["playlist_url"])
            entries = listing["entries"]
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
            if season is not None and episode is not None:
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
                return {"status": "adopted_existing",
                        "series": series["title"], "episode": label,
                        "title": target["title"], "path": existing}
            if (target["season"], target["episode"]) in \
                    scan_partials(series_dir):
                return {"status": "download_in_progress",
                        "series": series["title"], "episode": label,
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
            return {"status": "downloaded",
                    "series": series["title"], "episode": label,
                    "title": target["title"], "path": rel}


def make_handler(service, token=None):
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

        def do_GET(self):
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
                return self._send(404, {"error": "not found"})
            except (ValueError, KeyError) as exc:
                return self._send(400, {"error": str(exc)})

        def do_POST(self):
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
                    return self._send(200, service.play(
                        candidate_id=payload.get("candidate_id"),
                        series_id=payload.get("series_id"),
                        season=payload.get("season"),
                        episode=payload.get("episode")))
                return self._send(404, {"error": "not found"})
            except KeyError as exc:
                return self._send(404, {"error": str(exc)})
            except (ValueError, YtDlpError) as exc:
                return self._send(400, {"error": str(exc)})

    return Handler


def serve(config, bind=None, port=None):
    service = IndiearrService(config)
    server = ThreadingHTTPServer(
        (bind or config.get("api_bind") or "0.0.0.0",
         port or config.get("api_port") or 8904),
        make_handler(service, token=config.get("api_token")))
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

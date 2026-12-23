"""yt-dlp wrapper — invoked as an external binary (configurable path).

Indiearr itself is stdlib-only; yt-dlp is the one external tool,
exactly as the hand-rolled Planet 9 grab used it.
"""

import json
import re
import subprocess


class YtDlpError(RuntimeError):
    pass


# Errors that mean "this video cannot be fetched without access we
# do not have", as opposed to a transient/network failure. A sync
# must skip these and keep going: one members-only video in a
# playlist otherwise kills the whole run, every day, and blocks
# every series after it. The episode stays unrecorded, so a later
# sync picks it up if it ever becomes public.
_UNAVAILABLE_PATTERNS = [
    r"members[- ]only",
    r"join this channel to get access",
    r"only available for .* members",
    r"private video",
    r"video unavailable",
    r"this video is unavailable",
    r"removed by the uploader",
    r"sign in to confirm your age",
]


def is_unavailable_error(exc):
    """True if a YtDlpError means the video itself is inaccessible
    (members-only / private / removed), not a retryable failure."""
    text = str(exc).lower()
    return any(re.search(p, text) for p in _UNAVAILABLE_PATTERNS)


def dominant_channel(entries):
    """(channel_id, channel_name) of the channel that uploaded most
    playlist entries. The playlist *owner* is not reliable — fan-made
    playlists of a creator's series are common (the Neural Viz
    all-videos playlist is owned by someone else entirely), and the
    registry must pin the creator, not the playlist maker."""
    counts = {}
    names = {}
    for e in entries:
        cid = e.get("channel_id")
        if not cid:
            continue
        counts[cid] = counts.get(cid, 0) + 1
        if e.get("channel"):
            names[cid] = e["channel"]
    if not counts:
        return None, None
    best = max(counts, key=counts.get)
    return best, names.get(best)


class YtDlp:
    def __init__(self, path="yt-dlp", format_selector=None):
        self.path = path
        self.format_selector = format_selector

    def _run(self, args, timeout=600):
        cmd = [self.path, "--no-warnings"] + args
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=timeout)
        except FileNotFoundError:
            raise YtDlpError(
                f"yt-dlp not found at {self.path!r} — install yt-dlp "
                "or set ytdlp_path in config")
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip()[-800:]
            raise YtDlpError(f"yt-dlp failed ({proc.returncode}): {tail}")
        return proc.stdout

    def playlist_entries(self, url, limit=None, _uploads=False):
        """Flat-playlist listing: id/title/duration/channel per entry,
        in playlist (release) order. No per-video fetch.

        A channel page lists its tabs (Videos, Shorts...) rather than
        videos, each carrying the channel id: those are never episodes.
        When that is all a URL gives, the channel's uploads playlist
        (UC... -> UU...) is listed instead."""
        args = ["--flat-playlist", "-J"]
        if limit:
            args += ["--playlist-end", str(int(limit))]
        out = self._run(args + [url])
        data = json.loads(out)
        entries = data.get("entries") or [data]
        videos = [e for e in entries if e and _is_video_entry(e)]
        channel_id = data.get("channel_id") or ""
        if (not videos and not _uploads and entries
                and channel_id.startswith("UC") and len(channel_id) == 24):
            return self.playlist_entries(
                "https://www.youtube.com/playlist?list=UU" + channel_id[2:],
                limit=limit, _uploads=True)
        result = []
        for e in videos:
            if not e.get("id"):
                continue
            thumbs = e.get("thumbnails") or []
            thumbnail = e.get("thumbnail")
            if thumbs:
                thumbnail = max(
                    thumbs, key=lambda t: t.get("width") or 0) \
                    .get("url") or thumbnail
            result.append({
                "id": e["id"],
                "title": e.get("title"),
                "duration": e.get("duration"),
                "thumbnail": thumbnail,
                "channel_id": e.get("channel_id"),
                "channel": e.get("channel") or e.get("uploader"),
                "url": e.get("url") or
                       f"https://www.youtube.com/watch?v={e['id']}",
            })
        return {
            "title": data.get("title"),
            "channel_id": data.get("channel_id"),
            "channel": data.get("channel") or data.get("uploader"),
            "entries": result,
        }

    def video_metadata(self, video_id):
        out = self._run(["-J", "--no-playlist",
                         f"https://www.youtube.com/watch?v={video_id}"])
        data = json.loads(out)
        upload = data.get("upload_date") or ""
        aired = None
        if len(upload) == 8 and upload.isdigit():
            aired = f"{upload[:4]}-{upload[4:6]}-{upload[6:]}"
        thumbs = data.get("thumbnails") or []
        thumbnail = data.get("thumbnail")
        if thumbs:
            thumbnail = max(thumbs, key=lambda t: t.get("width") or 0) \
                .get("url") or thumbnail
        return {
            "id": data.get("id"),
            "title": data.get("title"),
            "description": data.get("description"),
            "aired": aired,
            "channel_id": data.get("channel_id"),
            "channel": data.get("channel") or data.get("uploader"),
            "duration": data.get("duration"),
            "thumbnail": thumbnail,
        }

    def download(self, video_id, dest_path):
        """Download one episode to dest_path (.mp4). H.264 <=1080p by
        default format selector (TV direct-play; AV1 avoided)."""
        args = ["--no-playlist", "--merge-output-format", "mp4",
                "-o", dest_path]
        if self.format_selector:
            args += ["-f", self.format_selector]
        args.append(f"https://www.youtube.com/watch?v={video_id}")
        self._run(args, timeout=3600)
        return dest_path


_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def _is_video_entry(entry):
    """A flat-playlist entry that is a single video: not a channel tab
    or nested playlist (those carry a channel/playlist id, not an
    11-character video id)."""
    if entry.get("_type") == "playlist":
        return False
    return bool(_VIDEO_ID.fullmatch(entry.get("id") or ""))

"""yt-dlp wrapper — invoked as an external binary (configurable path).

Indiearr itself is stdlib-only; yt-dlp is the one external tool,
exactly as the hand-rolled Planet 9 grab used it.
"""

import json
import subprocess


class YtDlpError(RuntimeError):
    pass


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

    def playlist_entries(self, url, limit=None):
        """Flat-playlist listing: id/title/duration/channel per entry,
        in playlist (release) order. No per-video fetch."""
        args = ["--flat-playlist", "-J"]
        if limit:
            args += ["--playlist-end", str(int(limit))]
        out = self._run(args + [url])
        data = json.loads(out)
        entries = data.get("entries") or [data]
        result = []
        for e in entries:
            if not e or not e.get("id"):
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

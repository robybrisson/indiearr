"""Live streams of YouTube episodes that are not downloaded yet.

Play on an episode Indiearr hasn't downloaded starts a stream session:
yt-dlp fetches the video and audio formats the library download would
use (it reads YouTube in chunks, which YouTube doesn't reset the way it
resets one long read), each into a pipe, and ffmpeg copies them, without
re-encoding, into an HLS playlist of short segments. The TV plays the
playlist as soon as its first segments exist (about 6 s), while ffmpeg
keeps adding segments far faster than playback.

A session is a folder under ``root`` named by an unguessable id: the TV
player cannot send the API token, so the id is the access check, like a
signed link. Sessions are deleted after ``max_age`` seconds.
"""

import os
import re
import secrets
import shutil
import subprocess
import threading
import time

PLAYLIST = "index.m3u8"
SEGMENT_SECONDS = 4
_NAME = re.compile(r"^(index\.m3u8|s\d{5}\.ts)$")
_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
CONTENT_TYPES = {".m3u8": "application/vnd.apple.mpegurl",
                 ".ts": "video/mp2t"}


class StreamError(RuntimeError):
    pass


class StreamSessions:
    def __init__(self, root, ytdlp_path, fmt=None, ffmpeg_path="ffmpeg",
                 max_age=6 * 3600, ready_segments=2, ready_timeout=45,
                 popen=None, clock=None, sleep=None):
        self.root = root
        self.ytdlp_path = ytdlp_path
        self.fmt = fmt
        self.ffmpeg_path = ffmpeg_path
        self.max_age = max_age
        self.ready_segments = ready_segments
        self.ready_timeout = ready_timeout
        self.popen = popen or subprocess.Popen
        self.clock = clock or time.time
        self.sleep = sleep or time.sleep
        self._lock = threading.Lock()
        self._by_video = {}  # video_id -> (session id, started at)

    # -- sessions ------------------------------------------------------

    def start(self, video_id):
        """Session id whose playlist is ready to play.

        A second Play of the same video while its session is fresh gets
        the same session: the segments are already there."""
        self.purge()
        with self._lock:
            known = self._by_video.get(video_id)
            if known and os.path.exists(self._path(known[0], PLAYLIST)):
                return known[0]
            sid = secrets.token_urlsafe(24)
            folder = os.path.join(self.root, sid)
            os.makedirs(folder)
            self._by_video[video_id] = (sid, self.clock())
        try:
            self._launch(video_id, folder)
            self._wait_ready(folder)
        except Exception:
            with self._lock:
                self._by_video.pop(video_id, None)
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return sid

    def format_ids(self, video_id):
        """The format ids yt-dlp picks for the configured format:
        ["137", "140"] for separate video and audio, ["18"] for one."""
        cmd = [self.ytdlp_path, "-q", "--no-warnings", "--print",
               "format_id"]
        if self.fmt:
            cmd += ["-f", self.fmt]
        cmd.append(watch_url(video_id))
        proc = self.popen(cmd, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True)
        out, err = proc.communicate(timeout=60)
        if proc.returncode != 0 or not out.strip():
            raise StreamError(f"yt-dlp could not pick formats: "
                              f"{(err or '').strip()[-300:]}")
        return out.strip().splitlines()[-1].split("+")

    def _launch(self, video_id, folder):
        ids = self.format_ids(video_id)[:2]
        inputs = []
        for n, fid in enumerate(ids):
            pipe = os.path.join(folder, f"in{n}")
            os.mkfifo(pipe)
            inputs.append(pipe)
        ffmpeg = [self.ffmpeg_path, "-nostdin", "-loglevel", "error"]
        for pipe in inputs:
            ffmpeg += ["-i", pipe]
        if len(inputs) == 2:
            ffmpeg += ["-map", "0:v:0", "-map", "1:a:0"]
        ffmpeg += ["-c", "copy", "-f", "hls",
                   "-hls_time", str(SEGMENT_SECONDS),
                   "-hls_playlist_type", "event",
                   "-hls_segment_filename", os.path.join(folder, "s%05d.ts"),
                   os.path.join(folder, PLAYLIST)]
        # ffmpeg first: opening a fifo for writing waits for its reader.
        self.popen(ffmpeg, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
        for fid, pipe in zip(ids, inputs):
            self.popen([self.ytdlp_path, "-q", "--no-warnings",
                        "--no-part", "-f", fid, "-o", pipe,
                        watch_url(video_id)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _wait_ready(self, folder):
        deadline = self.clock() + self.ready_timeout
        while True:
            if self._ready(folder):
                return
            if self.clock() >= deadline:
                raise StreamError("the stream did not start in time")
            self.sleep(0.25)

    def _ready(self, folder):
        try:
            with open(os.path.join(folder, PLAYLIST),
                      encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            return False
        return (text.count("#EXTINF") >= self.ready_segments
                or "#EXT-X-ENDLIST" in text)

    def purge(self):
        """Delete sessions older than ``max_age``."""
        if not os.path.isdir(self.root):
            os.makedirs(self.root, exist_ok=True)
            return
        cutoff = self.clock() - self.max_age
        for name in os.listdir(self.root):
            path = os.path.join(self.root, name)
            try:
                if os.path.getmtime(path) < cutoff:
                    shutil.rmtree(path, ignore_errors=True)
            except OSError:
                continue
        with self._lock:
            for vid, (sid, _) in list(self._by_video.items()):
                if not os.path.isdir(os.path.join(self.root, sid)):
                    self._by_video.pop(vid, None)

    # -- serving -------------------------------------------------------

    def _path(self, sid, name):
        return os.path.join(self.root, sid, name)

    def file(self, sid, name):
        """(path, content type) of a servable session file, or None."""
        if not _ID.match(sid or "") or not _NAME.match(name or ""):
            return None
        path = self._path(sid, name)
        if not os.path.isfile(path):
            return None
        return path, CONTENT_TYPES[os.path.splitext(name)[1]]


def watch_url(video_id):
    return f"https://www.youtube.com/watch?v={video_id}"

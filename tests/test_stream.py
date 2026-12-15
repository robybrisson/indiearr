import os
import tempfile
import threading
import unittest

from indiearr.stream import StreamError, StreamSessions

import test_api_episodes as base
from test_api_episodes import entry


class FakeSessions:
    def __init__(self):
        self.started = []

    def start(self, video_id):
        self.started.append(video_id)
        return "S" * 24

    def file(self, sid, name):
        return None


class StreamPlayTest(unittest.TestCase):
    setUp = base.EpisodesTest.setUp
    tearDown = base.EpisodesTest.tearDown
    use_fake = base.EpisodesTest.use_fake
    add_candidate = base.EpisodesTest.add_candidate

    def _series(self):
        cand = self.add_candidate(
            youtube_playlist_url="https://youtube.com/playlist?list=P")
        fake = self.use_fake({"https://youtube.com/playlist?list=P": [
            entry("v1", "Dave and Greg Episode 1"),
            entry("v2", "Dave and Greg Episode 2")]})
        sessions = FakeSessions()
        self.service._streams = lambda: sessions
        return cand, fake, sessions

    def test_not_downloaded_streams_and_downloads_in_background(self):
        cand, fake, sessions = self._series()
        done = threading.Event()
        real = self.service._play

        def tracked(**kw):
            try:
                return real(**kw)
            finally:
                if not kw.get("stream"):
                    done.set()
        self.service._play = tracked
        result = self.service.play(candidate_id=cand["id"], season=1,
                                   episode=2, stream=True)
        self.assertEqual(result["status"], "streaming")
        self.assertEqual(result["stream_path"],
                         "/stream/" + "S" * 24 + "/index.m3u8")
        self.assertEqual(result["episode"], "S01E02")
        self.assertEqual(sessions.started, ["v2"])
        self.assertTrue(done.wait(5))
        self.assertEqual([d[0] for d in fake.downloaded], ["v2"])
        # Next Play: the library copy, no stream.
        again = self.service.play(candidate_id=cand["id"], season=1,
                                  episode=2, stream=True)
        self.assertEqual(again["status"], "already_downloaded")
        self.assertEqual(sessions.started, ["v2"])

    def test_stream_files_never_wait_on_a_download(self):
        # The background library download holds the service lock for the
        # whole yt-dlp run; serving the playlist must not queue behind it.
        self.service.config["stream_root"] = self.tmp_stream_root()
        held = threading.Event()
        release = threading.Event()

        def download():
            with self.service._lock:
                held.set()
                release.wait(10)
        t = threading.Thread(target=download, daemon=True)
        t.start()
        self.assertTrue(held.wait(5))
        got = []
        reader = threading.Thread(target=lambda: got.append(
            self.service.stream_file("S" * 24, "index.m3u8")), daemon=True)
        reader.start()
        reader.join(2)
        answered = not reader.is_alive()
        release.set()
        t.join(5)
        self.assertTrue(answered, "stream_file waited on the download lock")
        self.assertEqual(got, [None])

    def tmp_stream_root(self):
        root = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(
            root, ignore_errors=True))
        return root

    def test_without_stream_still_downloads_first(self):
        cand, fake, sessions = self._series()
        result = self.service.play(candidate_id=cand["id"])
        self.assertEqual(result["status"], "downloaded")
        self.assertEqual(sessions.started, [])


class StreamSessionsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sessions = StreamSessions(self.tmp.name, "yt-dlp")

    def tearDown(self):
        self.tmp.cleanup()

    def _session(self, sid, playlist):
        folder = os.path.join(self.tmp.name, sid)
        os.makedirs(folder)
        with open(os.path.join(folder, "index.m3u8"), "w") as fh:
            fh.write(playlist)
        with open(os.path.join(folder, "s00000.ts"), "wb") as fh:
            fh.write(b"ts")
        return folder

    def test_only_playlist_and_segments_are_served(self):
        sid = "a" * 32
        self._session(sid, "#EXTM3U\n")
        self.assertEqual(self.sessions.file(sid, "index.m3u8")[1],
                         "application/vnd.apple.mpegurl")
        self.assertEqual(self.sessions.file(sid, "s00000.ts")[1],
                         "video/mp2t")
        for sid_, name in ((sid, "in0"), (sid, "../x"), ("..", "index.m3u8"),
                           ("short", "index.m3u8"), (sid, "s00001.ts")):
            self.assertIsNone(self.sessions.file(sid_, name), (sid_, name))

    def test_ready_after_two_segments_or_end(self):
        two = self._session("b" * 32, "#EXTINF:4,\ns0\n#EXTINF:4,\ns1\n")
        one = self._session("c" * 32, "#EXTINF:4,\ns0\n")
        short = self._session("d" * 32, "#EXTINF:3,\ns0\n#EXT-X-ENDLIST\n")
        self.assertTrue(self.sessions._ready(two))
        self.assertFalse(self.sessions._ready(one))
        self.assertTrue(self.sessions._ready(short))

    def test_not_ready_in_time_is_an_error(self):
        clock = [0.0]
        sessions = StreamSessions(
            self.tmp.name, "yt-dlp", ready_timeout=5,
            clock=lambda: clock[0],
            sleep=lambda s: clock.__setitem__(0, clock[0] + s))
        folder = self._session("e" * 32, "")
        with self.assertRaises(StreamError):
            sessions._wait_ready(folder)


if __name__ == "__main__":
    unittest.main()

import argparse
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from indiearr import cli
from indiearr.registry import Registry
from indiearr.ytdlp import YtDlpError, is_unavailable_error

MEMBERS_ONLY = (
    "yt-dlp failed (1): ERROR: [youtube] 1TkUHcPteMM: Join this "
    "channel to get access to members-only content like this video")


class FakeYt:
    """Playlist of three episodes; the middle one is members-only."""

    def playlist_entries(self, url):
        return {"entries": [
            {"id": "good1", "title": "Show - Episode 1: Start",
             "channel_id": "UCx", "channel": "Creator"},
            {"id": "1TkUHcPteMM", "title": "Show - Episode 2: Locked",
             "channel_id": "UCx", "channel": "Creator"},
            {"id": "good3", "title": "Show - Episode 3: After",
             "channel_id": "UCx", "channel": "Creator"},
        ]}

    def video_metadata(self, video_id):
        if video_id == "1TkUHcPteMM":
            raise YtDlpError(MEMBERS_ONLY)
        return {"description": "plot", "aired": "2026-12-01",
                "thumbnail": None}

    def download(self, video_id, dest):
        with open(dest, "wb") as fh:
            fh.write(b"video")


class TestUnavailableClassification(unittest.TestCase):
    def test_members_only_is_unavailable(self):
        self.assertTrue(is_unavailable_error(YtDlpError(MEMBERS_ONLY)))

    def test_private_and_removed_are_unavailable(self):
        for msg in ("ERROR: Private video. Sign in if you've been "
                    "granted access",
                    "ERROR: Video unavailable. This video has been "
                    "removed by the uploader"):
            self.assertTrue(is_unavailable_error(YtDlpError(msg)))

    def test_transient_errors_are_not_unavailable(self):
        for msg in ("yt-dlp failed (1): HTTP Error 503: Service "
                    "Unavailable",
                    "yt-dlp failed (1): Unable to download webpage: "
                    "timed out"):
            # 503 text contains "Unavailable" but not our patterns.
            self.assertFalse(is_unavailable_error(YtDlpError(msg)))


class TestSyncSkipsUnavailable(unittest.TestCase):
    def test_members_only_episode_does_not_block_the_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = Registry(os.path.join(tmp, "state.json"))
            series, _ = reg.add_series(
                "Show", "https://example.invalid/playlist",
                channel_id="UCx", channel_name="Creator")
            args = argparse.Namespace(dry_run=False, series=None)
            config = {"library_root": tmp, "ytdlp_path": "yt-dlp",
                      "format": None}
            with mock.patch.object(cli, "_ytdlp",
                                   return_value=FakeYt()):
                grabbed = cli._sync_series(args, config, reg, series)
            self.assertEqual(grabbed, 2)
            states = {vid: rec["state"]
                      for vid, rec in series["episodes"].items()}
            self.assertEqual(states, {"good1": "downloaded",
                                      "good3": "downloaded"})
            # Unrecorded on purpose: retried if it becomes public.
            self.assertNotIn("1TkUHcPteMM", series["episodes"])

    def test_transient_error_still_fails_loudly(self):
        class FlakyYt(FakeYt):
            def video_metadata(self, video_id):
                raise YtDlpError("yt-dlp failed (1): timed out")

        with tempfile.TemporaryDirectory() as tmp:
            reg = Registry(os.path.join(tmp, "state.json"))
            series, _ = reg.add_series(
                "Show", "https://example.invalid/playlist",
                channel_id="UCx", channel_name="Creator")
            args = argparse.Namespace(dry_run=False, series=None)
            config = {"library_root": tmp, "ytdlp_path": "yt-dlp",
                      "format": None}
            with mock.patch.object(cli, "_ytdlp",
                                   return_value=FlakyYt()):
                with self.assertRaises(YtDlpError):
                    cli._sync_series(args, config, reg, series)


if __name__ == "__main__":
    unittest.main()

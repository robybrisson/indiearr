import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from indiearr.registry import Registry
from indiearr.ytdlp import dominant_channel


class TestDominantChannel(unittest.TestCase):
    def test_majority_uploader_wins(self):
        entries = [
            {"channel_id": "UCcreator", "channel": "Neural Viz"},
            {"channel_id": "UCcreator", "channel": "Neural Viz"},
            {"channel_id": "UCother", "channel": "Someone Else"},
            {"channel_id": None, "channel": None},
        ]
        self.assertEqual(dominant_channel(entries),
                         ("UCcreator", "Neural Viz"))

    def test_no_channel_ids(self):
        self.assertEqual(dominant_channel([{"channel_id": None}]),
                         (None, None))
        self.assertEqual(dominant_channel([]), (None, None))


class TestReAddUpdates(unittest.TestCase):
    def test_readd_updates_options_keeps_episodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = Registry(os.path.join(tmp, "state.json"))
            series, created = reg.add_series(
                "Unanswered Oddities", "url",
                channel_id="UCwrong", channel_name="fart")
            self.assertTrue(created)
            Registry.record(
                series,
                {"video_id": "v1", "season": 1, "episode": 1,
                 "title": "Humans", "raw_title": "Humans"},
                "downloaded", file="x.mp4")
            again, created2 = reg.add_series(
                "Unanswered Oddities", "url",
                channel_id="UCcreator", channel_name="Neural Viz",
                ignore_patterns=[r"^(?!Unanswered Oddities).*$"])
            self.assertFalse(created2)
            self.assertEqual(again["channel_id"], "UCcreator")
            self.assertEqual(again["channel_name"], "Neural Viz")
            self.assertIn("v1", again["episodes"])


if __name__ == "__main__":
    unittest.main()

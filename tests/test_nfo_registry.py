import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from indiearr.nfo import clean_plot, episode_nfo, tvshow_nfo
from indiearr.registry import Registry


class TestNfo(unittest.TestCase):
    def test_tvshow_structure(self):
        nfo = tvshow_nfo("Planet 9", plot="Eva and B1.", year=2026,
                         premiered="2026-08-10",
                         genres=["Science Fiction", "Mystery"],
                         studio="Last Sumerian")
        for frag in ["<tvshow>", "<title>Planet 9</title>",
                     "<originaltitle>Planet 9</originaltitle>",
                     "<year>2026</year>",
                     "<premiered>2026-08-10</premiered>",
                     "<genre>Science Fiction</genre>",
                     "<genre>Mystery</genre>",
                     "<studio>Last Sumerian</studio>",
                     "<lockdata>true</lockdata>", "</tvshow>"]:
            self.assertIn(frag, nfo)

    def test_episode_structure(self):
        nfo = episode_nfo("Part 1", 2, 1, aired="2026-11-27",
                          plot="The story continues.")
        for frag in ["<episodedetails>", "<title>Part 1</title>",
                     "<season>2</season>", "<episode>1</episode>",
                     "<aired>2026-11-27</aired>",
                     "<lockdata>true</lockdata>", "</episodedetails>"]:
            self.assertIn(frag, nfo)

    def test_escaping_and_omission(self):
        nfo = episode_nfo("Fish & Chips <Deluxe>", 1, 1)
        self.assertIn("Fish &amp; Chips &lt;Deluxe&gt;", nfo)
        self.assertNotIn("<aired>", nfo)
        self.assertNotIn("<plot>", nfo)

    def test_clean_plot(self):
        desc = ("Eva finds the ruins.\n\nSubscribe for more!\n"
                "https://example.com\n#scifi #ai")
        self.assertEqual(clean_plot(desc), "Eva finds the ruins.")
        self.assertIsNone(clean_plot(""))
        self.assertIsNone(clean_plot(None))


class TestRegistry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "state.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_find_save_reload(self):
        reg = Registry(self.path)
        series, created = reg.add_series(
            "Planet 9", "https://youtube.com/playlist?list=X",
            channel_id="UCabc", channel_name="Last Sumerian")
        self.assertTrue(created)
        again, created2 = reg.add_series(
            "Planet 9", "https://youtube.com/playlist?list=X")
        self.assertFalse(created2)
        self.assertIs(again, series)
        reg.save()
        reg2 = Registry(self.path)
        found = reg2.find("planet-9")
        self.assertEqual(found["channel_id"], "UCabc")
        self.assertEqual(reg2.find("Planet 9")["id"], "planet-9")

    def test_diff_new_vs_seen(self):
        reg = Registry(self.path)
        series, _ = reg.add_series("Planet 9", "url")
        Registry.record(series,
                        {"video_id": "v1", "season": 1, "episode": 1,
                         "title": "Chapter 1", "raw_title": "Chapter 1"},
                        "downloaded", file="Planet 9/Season 01/x.mp4")
        mapped = [
            {"video_id": "v1", "kind": "episode"},
            {"video_id": "v2", "kind": "episode"},
            {"video_id": "comp", "kind": "compilation"},
        ]
        new, skipped, seen = Registry.diff(series, mapped)
        self.assertEqual([m["video_id"] for m in new], ["v2"])
        self.assertEqual([m["video_id"] for m in seen], ["v1"])
        self.assertEqual([m["video_id"] for m in skipped], ["comp"])

    def test_state_is_valid_json(self):
        reg = Registry(self.path)
        reg.add_series("Echo Hunter", "url2")
        reg.save()
        with open(self.path) as fh:
            data = json.load(fh)
        self.assertEqual(data["series"][0]["title"], "Echo Hunter")


if __name__ == "__main__":
    unittest.main()

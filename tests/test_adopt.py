import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from indiearr.adopt import (is_partial, match_adoption, scan_library,
                            scan_partials)


def mapped_ep(video_id, season, episode, kind="episode"):
    return {"video_id": video_id, "kind": kind, "season": season,
            "episode": episode, "title": video_id, "raw_title": video_id}


class TestScanLibrary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.series_dir = os.path.join(self.tmp.name, "Planet 9")
        for rel in [
            "Season 01/Planet 9 - S01E01.mp4",
            "Season 01/Planet 9 - S01E01.nfo",
            "Season 01/Planet 9 - S01E02.mp4",
            "Season 02/Planet 9 - S02E01.mkv",
            # partials must not count as owned
            "Season 02/Planet 9 - S02E02.f137.mp4",
            "Season 02/Planet 9 - S02E02.temp.mp4",
            "Season 02/Planet 9 - S02E03.mp4.part",
            "poster.jpg",
        ]:
            path = os.path.join(self.series_dir, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write("x")

    def tearDown(self):
        self.tmp.cleanup()

    def test_scan_finds_episodes_skips_partials(self):
        found = scan_library(self.series_dir)
        self.assertEqual(sorted(found), [(1, 1), (1, 2), (2, 1)])
        self.assertEqual(
            found[(1, 1)],
            os.path.join("Planet 9", "Season 01",
                         "Planet 9 - S01E01.mp4"))

    def test_scan_missing_dir(self):
        self.assertEqual(scan_library("/nonexistent/series"), {})

    def test_scan_partials(self):
        self.assertEqual(scan_partials(self.series_dir),
                         {(2, 2), (2, 3)})

    def test_is_partial(self):
        self.assertTrue(is_partial("Show - S01E07.f137.mp4"))
        self.assertTrue(is_partial("Show - S01E07.temp.mp4"))
        self.assertTrue(is_partial("Show - S01E07.mp4.part"))
        self.assertFalse(is_partial("Show - S01E07.mp4"))


class TestMatchAdoption(unittest.TestCase):
    def test_adopt_already_missing_unmatched(self):
        mapped = [
            mapped_ep("v1", 1, 1),
            mapped_ep("v2", 1, 2),
            mapped_ep("v3", 1, 3),
            mapped_ep("comp", None, None, kind="compilation"),
        ]
        on_disk = {(1, 1): "Show/Season 01/a.mp4",
                   (1, 2): "Show/Season 01/b.mp4",
                   (1, 9): "Show/Season 01/z.mp4"}
        known = {"v2": {"state": "downloaded", "season": 1,
                        "episode": 2}}
        adopt, already, missing, unmatched = match_adoption(
            mapped, on_disk, known)
        self.assertEqual([(i["video_id"], f) for i, f in adopt],
                         [("v1", "Show/Season 01/a.mp4")])
        self.assertEqual([i["video_id"] for i in already], ["v2"])
        self.assertEqual([i["video_id"] for i in missing], ["v3"])
        self.assertEqual(unmatched, {(1, 9): "Show/Season 01/z.mp4"})

    def test_adopted_episode_diffs_as_seen(self):
        # After adoption, Registry.diff must treat the episode as
        # in-library so sync downloads nothing already owned.
        from indiearr.registry import Registry
        series = {"title": "Show", "episodes": {}}
        item = mapped_ep("v1", 1, 1)
        Registry.record(series, item, "downloaded",
                        file="Show/Season 01/a.mp4")
        new, skipped, seen = Registry.diff(series, [item])
        self.assertEqual(new, [])
        self.assertEqual([i["video_id"] for i in seen], ["v1"])


if __name__ == "__main__":
    unittest.main()

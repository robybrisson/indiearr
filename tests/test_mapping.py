import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from indiearr.mapping import clean_title, classify, is_compilation, \
    looks_newest_first, map_entries, season_hint

PLANET9 = {"title": "Planet 9", "aliases": ["Planet Nine"]}


def entry(vid, title):
    return {"id": vid, "title": title, "duration": 180,
            "channel_id": "UCtest"}


class TestCleanTitle(unittest.TestCase):
    def test_planet9_season2_part1(self):
        self.assertEqual(
            clean_title("PLANET NINE – Season 2 | Part 1 | Sci-Fi Series | 4K",
                        "Planet 9", ["Planet Nine"]),
            "Part 1")

    def test_chapter_kept(self):
        self.assertEqual(clean_title("Planet 9 - Chapter 1", "Planet 9"),
                         "Chapter 1")

    def test_episode_descriptive(self):
        self.assertEqual(
            clean_title("Unanswered Oddities - Episode 7: Exercise",
                        "Unanswered Oddities"),
            "Exercise")

    def test_bracket_tags_dropped(self):
        self.assertEqual(
            clean_title("Echo Hunter [4K] (Official)", "Echo Hunter"),
            "Echo Hunter")

    def test_real_planet9_titles(self):
        cases = [
            ("PLANET 9 |  AI Sci-Fi Short  Series — Episode 1", "Episode 1"),
            ("PLANET 9 | Chapter 2 — AI Sci-Fi Short Film", "Chapter 2"),
            ("PLANET 9 — Chapter 5: Welcome Home | Sci-Fi Short Film",
             "Welcome Home"),
            ("Planet 9 Chapter 7 | AI Sci-Fi Short Movie", "Chapter 7"),
            ("Planet 9 | Episodes 8 & 9 — AI Sci-Fi Short Series",
             "Episodes 8 & 9"),
            ("PLANET 9 — The Awakening | Season 1 Finale - (Sci-Fi Series)",
             "The Awakening"),
        ]
        for raw, expected in cases:
            self.assertEqual(
                clean_title(raw, "Planet 9", ["Planet Nine"]), expected, raw)

    def test_fallback_raw(self):
        self.assertEqual(clean_title("Something Entirely", "Other"),
                         "Something Entirely")


class TestClassify(unittest.TestCase):
    def test_compilations(self):
        for title in ["Planet 9 Complete Season 1",
                      "The Chronicles of Bone - Full Season",
                      "All Episodes Marathon",
                      "Episodes 1-5 Compilation"]:
            self.assertTrue(is_compilation(title), title)

    def test_part1_is_episode(self):
        kind, season = classify(
            entry("a", "PLANET NINE – Season 2 | Part 1 | 4K"), PLANET9)
        self.assertEqual((kind, season), ("episode", 2))

    def test_prologue_season_zero(self):
        kind, season = classify(
            entry("a", "Chronicles of Bone Prologue: The Fairy"),
            {"title": "The Chronicles of Bone"})
        self.assertEqual((kind, season), ("episode", 0))

    def test_ignore_pattern_spinoff(self):
        series = {"title": "Unanswered Oddities",
                  "ignore_patterns": [r"tigg talk"]}
        kind, _ = classify(entry("a", "Tigg Talk - Ep. 348"), series)
        self.assertEqual(kind, "ignored")

    def test_ignore_video_id(self):
        series = {"title": "X", "ignore_video_ids": ["abc"]}
        kind, _ = classify(entry("abc", "Episode 1"), series)
        self.assertEqual(kind, "ignored")

    def test_season_map_wins(self):
        series = {"title": "X", "season_map": [[r"special", 0]]}
        kind, season = classify(entry("a", "Christmas Special"), series)
        self.assertEqual((kind, season), ("episode", 0))

    def test_season_hint(self):
        self.assertEqual(season_hint("Show S02E03"), 2)
        self.assertEqual(season_hint("Show Season 3 Episode 1"), 3)
        self.assertIsNone(season_hint("Chapter 4"))


class TestMapEntries(unittest.TestCase):
    def test_planet9_shape(self):
        entries = [entry(f"v{i}", f"Planet 9 - Chapter {i}")
                   for i in range(1, 10)]
        entries.append(entry("comp", "Planet 9 Complete Season 1"))
        entries.append(entry(
            "s2", "PLANET NINE – Season 2 | Part 1 | Sci-Fi Series | 4K"))
        mapped = map_entries(entries, PLANET9)
        eps = [(m["season"], m["episode"]) for m in mapped
               if m["kind"] == "episode"]
        self.assertEqual(eps, [(1, i) for i in range(1, 10)] + [(2, 1)])
        skipped = [m for m in mapped if m["kind"] != "episode"]
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0]["kind"], "compilation")
        self.assertEqual(mapped[-1]["title"], "Part 1")

    def test_numbering_stable_with_known(self):
        known = {"v1": {"season": 1, "episode": 1, "state": "downloaded"},
                 "v2": {"season": 1, "episode": 2, "state": "downloaded"}}
        entries = [entry("v1", "Chapter 1"), entry("v2", "Chapter 2"),
                   entry("v3", "Chapter 3")]
        mapped = map_entries(entries, PLANET9, known)
        self.assertEqual([m["episode"] for m in mapped], [1, 2, 3])
        self.assertEqual([m["is_new"] for m in mapped],
                         [False, False, True])

    def test_reversed_playlist(self):
        entries = [entry("v3", "Chapter 3"), entry("v2", "Chapter 2"),
                   entry("v1", "Chapter 1")]
        series = dict(PLANET9, order="reversed")
        mapped = map_entries(entries, series)
        self.assertEqual([(m["video_id"], m["episode"]) for m in mapped],
                         [("v1", 1), ("v2", 2), ("v3", 3)])
        self.assertTrue(looks_newest_first(entries))
        self.assertFalse(looks_newest_first(list(reversed(entries))))

    def test_release_order_prequal(self):
        entries = [entry("a", "Echo Hunter"),
                   entry("b", "Echo Hunter: A Memory Too Far")]
        mapped = map_entries(entries, {"title": "Echo Hunter"})
        self.assertEqual([m["episode"] for m in mapped], [1, 2])


if __name__ == "__main__":
    unittest.main()

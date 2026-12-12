"""Discovery parsers (real-page fixtures), dedupe, ranking, API."""

import json
import os
import tempfile
import unittest

from indiearr.api import IndiearrService, candidate_view
from indiearr.discovery.model import CandidateStore, dedupe, \
    new_candidate, normalize
from indiearr.discovery.ranking import junk_reason, rank, \
    score_candidate
from indiearr.discovery.sources import (
    glu_series_title, parse_aiflix_detail, parse_aiflix_listing,
    parse_amc_detail, parse_amc_listing, parse_glu_detail,
    parse_rembox_detail, parse_count, sitemap_urls)

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as fh:
        return fh.read()


class TestParsers(unittest.TestCase):
    def test_amc_listing_tiles(self):
        cands = parse_amc_listing(fixture("amc_listing.html"))
        self.assertEqual(len(cands), 3)
        bone = next(c for c in cands
                    if c["title"] == "The Chronicles of Bone")
        self.assertEqual(bone["creator"], "Kavan the Kid")
        self.assertEqual(bone["episode_count"], 13)
        self.assertIn("Dark Fantasy", bone["genres"])
        self.assertAlmostEqual(
            bone["sources"]["aimoviectrl"]["score"], 57.8)
        self.assertTrue(bone["poster_url"].startswith("https://"))

    def test_amc_detail(self):
        cand = parse_amc_detail(
            fixture("amc_detail.html"),
            "https://aimoviectrl.com/series/the-chronicles-of-bone/")
        self.assertEqual(cand["title"], "The Chronicles of Bone")
        self.assertEqual(cand["creator"], "Kavan the Kid")
        self.assertEqual(cand["youtube_channel_url"],
                         "https://www.youtube.com/@kavanthekid")
        self.assertEqual(cand["views"], 46_500_000)
        self.assertEqual(cand["runtime_minutes"], 19)
        self.assertEqual(cand["status"], "running")
        self.assertGreaterEqual(len(cand["episode_views"]), 5)
        self.assertIn(801_000, cand["episode_views"])

    def test_aiflix_listing_and_detail(self):
        items = parse_aiflix_listing(fixture("aiflix_listing.html"))
        self.assertEqual(len(items), 50)  # ranked top-50
        self.assertEqual(items[0][2], "The Marauders: Untold")
        cand = parse_aiflix_detail(
            fixture("aiflix_detail.html"),
            "https://theaiflix.com/title/the-marauders-untold")
        self.assertEqual(cand["episode_count"], 14)
        self.assertEqual(cand["genres"], ["Fantasy", "Drama"])
        self.assertEqual(cand["year"], 2026)
        self.assertEqual(
            cand["youtube_video_urls"],
            ["https://www.youtube.com/watch?v=ZrcSrJoXppA"])

    def test_rembox_detail_episodes(self):
        cand = parse_rembox_detail(
            fixture("rembox_detail.html"),
            "https://rembox.app/title/echo-hunter")
        self.assertEqual(cand["title"], "Echo Hunter")
        self.assertEqual(cand["creator"], "Kavan the Kid")
        self.assertGreaterEqual(len(cand["youtube_video_urls"]), 2)
        self.assertEqual(cand["runtime_minutes"], 23)

    def test_glu_detail_and_title_grouping(self):
        video = parse_glu_detail(fixture("glu_detail.html"),
                                 "https://glu.tv/f/x/")
        self.assertIsNotNone(video)
        self.assertEqual(
            glu_series_title(
                "THE TENDER TRAP — EPISODE 5 | AI GL SERIES 2026"),
            "The Tender Trap")
        self.assertIsNone(glu_series_title("A Standalone Film"))

    def test_hermes_sample_fixtures(self):
        # Real pages sampled by Hermes (2026-12-12), public fixtures.
        for name in ("aimoviectrl-sample1.html",
                     "aimoviectrl-sample2.html",
                     "aimoviectrl-sample3.html"):
            cand = parse_amc_detail(
                fixture(name), "https://aimoviectrl.com/series/x/")
            self.assertIsNotNone(cand, name)
            self.assertTrue(cand["title"])
            self.assertIsNotNone(
                cand["sources"]["aimoviectrl"]["score"])
            self.assertTrue(cand["youtube_video_urls"])
        # aiflix-sample1 is a Movie, not a series: rejected.
        self.assertIsNone(parse_aiflix_detail(
            fixture("aiflix-sample1.html"),
            "https://theaiflix.com/title/x"))
        for name in ("aiflix-sample2.html", "aiflix-sample3.html"):
            cand = parse_aiflix_detail(
                fixture(name), "https://theaiflix.com/title/x")
            self.assertIsNotNone(cand, name)
            self.assertGreater(cand["episode_count"], 1)

    def test_helpers(self):
        self.assertEqual(parse_count("46.5M"), 46_500_000)
        self.assertEqual(parse_count("801K"), 801_000)
        self.assertEqual(parse_count("1,234"), 1234)
        self.assertEqual(
            sitemap_urls("<url><loc>https://x.test/a</loc></url>"),
            ["https://x.test/a"])
        self.assertEqual(normalize("The Chronicles of Bone!"),
                         "chronicles of bone")


class TestDedupe(unittest.TestCase):
    def test_merges_same_series_across_sources(self):
        a = new_candidate("aimoviectrl", "https://a.test/bone",
                          title="The Chronicles of Bone",
                          creator="Kavan the Kid", episode_count=13,
                          source_score=57.8)
        b = new_candidate("rembox", "https://r.test/bone",
                          title="Chronicles of Bone",
                          creator="Kavan the Kid",
                          youtube_channel_url=
                          "https://www.youtube.com/@kavanthekid",
                          genres=["Dark Fantasy"])
        merged = dedupe([a, b])
        self.assertEqual(len(merged), 1)
        self.assertEqual(set(merged[0]["sources"]),
                         {"aimoviectrl", "rembox"})
        self.assertEqual(merged[0]["genres"], ["Dark Fantasy"])
        self.assertEqual(merged[0]["episode_count"], 13)

    def test_impostor_series_stay_separate(self):
        a = new_candidate("aimoviectrl", "https://a.test/bh1",
                          title="Bounty Hunters", creator="VORON",
                          episode_count=5)
        b = new_candidate("glu", "https://g.test/bh2",
                          title="Bounty Hunters", creator="Golden City",
                          episode_count=9)
        self.assertEqual(len(dedupe([a, b])), 2)

    def test_creatorless_merges_when_unambiguous(self):
        a = new_candidate("aiflix", "https://a.test/x",
                          title="Planet 9", creator=None,
                          episode_count=10)
        b = new_candidate("aimoviectrl", "https://b.test/x",
                          title="Planet 9", creator="Last Sumerian",
                          episode_count=10)
        merged = dedupe([a, b])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["creator"], "Last Sumerian")


class TestRanking(unittest.TestCase):
    def _bone(self):
        return new_candidate(
            "aimoviectrl", "https://a.test/bone",
            title="The Chronicles of Bone", creator="Kavan the Kid",
            episode_count=13, views=46_500_000, runtime_minutes=19,
            source_score=57.8,
            episode_views=[5_700_000, 801_000, 1_500_000, 7_700_000])

    def test_breakdown_is_transparent(self):
        score, breakdown = score_candidate(self._bone())
        self.assertGreater(score, 50)
        self.assertAlmostEqual(
            score, sum(b["points"] for b in breakdown.values()),
            places=1)
        self.assertIn("57", breakdown["curation"]["detail"]
                      .replace("58", "57"))

    def test_junk_filters(self):
        micro = new_candidate("glu", "https://g.test/1",
                              title="Married to the CEO Billionaire",
                              creator="X", episode_count=40)
        self.assertIn("micro-drama", junk_reason(micro))
        pilot = new_candidate("aimoviectrl", "https://a.test/2",
                              title="Kenopsia", creator="Y",
                              episode_count=1)
        self.assertIn("episode", junk_reason(pilot))
        vertical = new_candidate("aiflix", "https://a.test/3",
                                 title="Short Tales", creator="Z",
                                 episode_count=20, runtime_minutes=1)
        self.assertIn("runtime", junk_reason(vertical))
        self.assertIsNone(junk_reason(self._bone()))

    def test_rank_orders_and_filters(self):
        junk = new_candidate("glu", "https://g.test/1",
                             title="Alpha CEO's Secret Wife",
                             creator="X", episode_count=99,
                             views=500_000_000)
        ranked = rank([junk, self._bone()])
        self.assertEqual([c["title"] for c in ranked],
                         ["The Chronicles of Bone"])
        with_junk = rank([junk, self._bone()], include_junk=True)
        self.assertEqual(len(with_junk), 2)
        self.assertIsNotNone(with_junk[-1]["junk_reason"])


class TestApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.config = {
            "state_path": os.path.join(self.tmp.name, "state.json"),
            "discovery_path": os.path.join(self.tmp.name,
                                           "discovery.json"),
            "library_root": os.path.join(self.tmp.name, "library"),
            "ytdlp_path": "yt-dlp", "format": None,
            "discovery_thresholds": None, "api_token": None,
        }
        store = CandidateStore(self.config["discovery_path"])
        cand = new_candidate(
            "aimoviectrl", "https://a.test/bone",
            title="The Chronicles of Bone", creator="Kavan the Kid",
            episode_count=13, genres=["Dark Fantasy"], year=2025,
            views=46_500_000, source_score=57.8,
            youtube_channel_url=
            "https://www.youtube.com/@kavanthekid")
        store.replace(rank([cand]))

    def tearDown(self):
        self.tmp.cleanup()

    def test_discover_shape_for_row_merging(self):
        service = IndiearrService(self.config)
        result = service.discover(limit=10)
        self.assertEqual(result["total"], 1)
        view = result["candidates"][0]
        self.assertEqual(view["network"], "YouTube")
        self.assertEqual(view["genres"], ["Dark Fantasy"])
        self.assertEqual(view["year"], 2025)
        self.assertGreater(view["rating"], 0)
        self.assertEqual(view["popularity"], 46_500_000)
        self.assertFalse(view["followed"])
        # Genre filter.
        self.assertEqual(service.discover(genre="Comedy")["total"], 0)
        self.assertEqual(
            service.discover(genre="dark fantasy")["total"], 1)

    def test_candidate_view_is_json_serializable(self):
        cand = CandidateStore(
            self.config["discovery_path"]).candidates[0]
        json.dumps(candidate_view(cand))

    def test_follow_and_play_with_stubbed_ytdlp(self):
        import indiearr.api as api
        from indiearr.discovery.model import new_candidate
        store = CandidateStore(self.config["discovery_path"])
        cand = new_candidate(
            "rembox", "https://r.test/bone",
            title="The Chronicles of Bone", creator="Kavan the Kid",
            episode_count=13,
            youtube_channel_url=
            "https://www.youtube.com/@kavanthekid")
        store.replace(rank([cand]))

        class FakeYtDlp:
            def __init__(self, *a, **k):
                pass

            def playlist_entries(self, url):
                return {"title": "uploads", "channel_id": "UC1",
                        "channel": "Kavan the Kid",
                        "entries": [
                            {"id": "v1", "title": "Bone Chapter One",
                             "channel_id": "UC1",
                             "channel": "Kavan the Kid"},
                            {"id": "v2", "title": "Bone Chapter Two",
                             "channel_id": "UC1",
                             "channel": "Kavan the Kid"}]}

            def video_metadata(self, video_id):
                return {"description": "plot", "aired": "2026-01-01",
                        "thumbnail": None}

            def download(self, video_id, dest):
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as fh:
                    fh.write(b"fake")

        original = api.YtDlp
        api.YtDlp = FakeYtDlp
        try:
            service = IndiearrService(self.config)
            view, created, summary = service.follow(cand["id"])
            self.assertTrue(created)
            self.assertEqual(summary["episodes_mapped"], 2)
            result = service.play(candidate_id=cand["id"])
            self.assertEqual(result["status"], "downloaded")
            self.assertEqual(result["episode"], "S01E01")
            again = service.play(candidate_id=cand["id"],
                                 season=1, episode=1)
            self.assertEqual(again["status"], "already_downloaded")
            # Followed flag now set in discover.
            found = service.discover()["candidates"][0]
            self.assertTrue(found["followed"])
        finally:
            api.YtDlp = original

    def test_health_and_series_empty(self):
        service = IndiearrService(self.config)
        self.assertTrue(service.health()["ok"])
        self.assertEqual(service.series(), {"series": []})


if __name__ == "__main__":
    unittest.main()

import json
import os
import tempfile
import unittest

from indiearr.api import IndiearrService
from indiearr.discovery.model import CandidateStore, new_candidate
from indiearr.registry import Registry
from indiearr.ytdlp import YtDlpError


def entry(vid, title, duration=600, channel_id="UC1"):
    return {"id": vid, "title": title, "duration": duration,
            "thumbnail": None, "channel_id": channel_id,
            "channel": "Creator",
            "url": f"https://www.youtube.com/watch?v={vid}"}


class FakeYt:
    def __init__(self, listings):
        self.listings = listings
        self.calls = []
        self.downloaded = []

    def playlist_entries(self, url, limit=None):
        self.calls.append(url)
        result = self.listings[url]
        if isinstance(result, Exception):
            raise result
        return {"title": "x", "channel_id": "UC1",
                "channel": "Creator", "entries": list(result)}

    def video_metadata(self, video_id):
        return {"id": video_id, "title": "t", "description": "plot",
                "aired": "2026-01-01", "channel_id": "UC1",
                "channel": "Creator", "duration": 600,
                "thumbnail": None}

    def download(self, video_id, dest):
        self.downloaded.append((video_id, dest))
        with open(dest, "wb") as fh:
            fh.write(b"video")
        return dest


class EpisodesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        self.config = {
            "state_path": os.path.join(root, "state.json"),
            "discovery_path": os.path.join(root, "discovery.json"),
            "library_root": os.path.join(root, "library"),
            "ytdlp_path": "yt-dlp", "format": None,
        }
        self.service = IndiearrService(self.config)

    def tearDown(self):
        self.tmp.cleanup()

    def use_fake(self, listings):
        fake = FakeYt(listings)
        self.service._ytdlp = lambda: fake
        return fake

    def add_candidate(self, **fields):
        cand = new_candidate("test", "https://example.invalid",
                             title="Dave and Greg",
                             creator="StormtrooperVlogs", **fields)
        store = CandidateStore(self.config["discovery_path"])
        store.candidates.append(cand)
        store.save()
        return cand

    def test_candidate_playlist_episodes_grouped_and_cached(self):
        cand = self.add_candidate(
            youtube_playlist_url="https://youtube.com/playlist?list=P",
            episode_count=3)
        fake = self.use_fake({
            "https://youtube.com/playlist?list=P": [
                entry("v1", "Dave and Greg - Episode 1: Start"),
                entry("v2", "Dave and Greg - Episode 2: Middle"),
                entry("v3", "Dave and Greg Season 2 Episode 1: Back"),
                entry("vx", "Dave and Greg - Complete Season 1"),
            ]})
        result = self.service.episodes(cand["id"])
        self.assertFalse(result["followed"])
        self.assertEqual(result["candidate_id"], cand["id"])
        self.assertEqual(
            [(e["season"], e["episode"], e["video_id"])
             for e in result["episodes"]],
            [(1, 1, "v1"), (1, 2, "v2"), (2, 1, "v3")])
        self.assertEqual([s["season"] for s in result["seasons"]],
                         [1, 2])
        ep = result["episodes"][0]
        self.assertEqual(ep["duration_seconds"], 600)
        self.assertIn("v1", ep["thumbnail"])
        self.assertFalse(ep["downloaded"])
        self.service.episodes(cand["id"])
        self.assertEqual(len(fake.calls), 1)  # cached listing

    def test_candidate_channel_fallback_to_known_videos(self):
        cand = self.add_candidate(
            youtube_channel_url="https://www.youtube.com/@gone",
            youtube_video_urls=[
                "https://www.youtube.com/watch?v=bicn49cBQKM"],
            episode_count=13)
        self.use_fake({
            "https://www.youtube.com/@gone/videos":
                YtDlpError("404")})
        result = self.service.episodes(cand["id"])
        self.assertEqual(result["resolution"]["source"], "videos")
        self.assertIn("unavailable", result["resolution"]["warning"])
        self.assertEqual(result["episode_count"], 1)
        self.assertEqual(result["episode_count_expected"], 13)
        self.assertEqual(result["episodes"][0]["video_id"],
                         "bicn49cBQKM")

    def test_followed_series_episodes_carry_state(self):
        registry = Registry(self.config["state_path"])
        series, _ = registry.add_series(
            "Planet 9", "https://youtube.com/playlist?list=P9",
            channel_id="UC1")
        Registry.record(series, {
            "video_id": "p1", "season": 1, "episode": 1,
            "title": "One", "raw_title": "Planet 9 Chapter 1"},
            "downloaded", file="Planet 9/Season 01/x.mp4")
        registry.save()
        self.use_fake({
            "https://youtube.com/playlist?list=P9": [
                entry("p1", "Planet 9 Chapter 1"),
                entry("p2", "Planet 9 Chapter 2"),
                entry("zz", "Other Channel Video",
                      channel_id="UCother"),
            ]})
        result = self.service.episodes("planet-9")
        self.assertTrue(result["followed"])
        self.assertEqual(len(result["episodes"]), 2)
        self.assertTrue(result["episodes"][0]["downloaded"])
        self.assertFalse(result["episodes"][1]["downloaded"])

    def test_play_episode_3_by_season_episode_and_video_id(self):
        cand = self.add_candidate(
            youtube_playlist_url="https://youtube.com/playlist?list=P")
        fake = self.use_fake({
            "https://youtube.com/playlist?list=P": [
                entry("v1", "Dave and Greg Episode 1"),
                entry("v2", "Dave and Greg Episode 2"),
                entry("v3", "Dave and Greg Episode 3"),
            ]})
        result = self.service.play(candidate_id=cand["id"],
                                   season=1, episode=3)
        self.assertEqual(result["status"], "downloaded")
        self.assertEqual(result["episode"], "S01E03")
        self.assertEqual(result["video_id"], "v3")
        self.assertEqual(fake.downloaded[0][0], "v3")
        # Followed by the play; video_id selects directly now.
        again = self.service.play(series_id="dave-and-greg",
                                  video_id="v3")
        self.assertEqual(again["status"], "already_downloaded")
        with self.assertRaises(KeyError):
            self.service.play(series_id="dave-and-greg",
                              video_id="nope")
        registry = Registry(self.config["state_path"])
        self.assertIsNotNone(registry.find("dave-and-greg"))

    def test_play_download_asks_jellyfin_to_scan(self):
        # The TV only finds the episode once Jellyfin has it; Jellyfin's
        # own watcher took about a minute (Skyrim Cinematic Series).
        cand = self.add_candidate(
            youtube_playlist_url="https://youtube.com/playlist?list=P")
        self.use_fake({"https://youtube.com/playlist?list=P": [
            entry("v1", "Dave and Greg Episode 1")]})
        refreshed = []

        class FakeJellyfin:
            configured = True

            def refresh_library(self):
                refreshed.append(True)
        self.service._jellyfin = FakeJellyfin
        threads = []
        announce = self.service._announce
        self.service._announce = lambda: threads.append(announce())
        result = self.service.play(candidate_id=cand["id"])
        self.assertEqual(result["status"], "downloaded")
        for thread in threads:
            thread.join(5)
        self.assertEqual(refreshed, [True])
        # Already downloaded: Jellyfin has it, no new scan.
        again = self.service.play(candidate_id=cand["id"])
        self.assertEqual(again["status"], "already_downloaded")
        self.assertEqual(refreshed, [True])

    def test_play_without_jellyfin_config_still_downloads(self):
        cand = self.add_candidate(
            youtube_playlist_url="https://youtube.com/playlist?list=P")
        self.use_fake({"https://youtube.com/playlist?list=P": [
            entry("v1", "Dave and Greg Episode 1")]})
        result = self.service.play(candidate_id=cand["id"])
        self.assertEqual(result["status"], "downloaded")
        self.assertIsNone(self.service._announce())


if __name__ == "__main__":
    unittest.main()

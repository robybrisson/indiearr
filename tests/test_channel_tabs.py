"""A channel URL must never turn its channel id into episodes."""

import json
import unittest

from indiearr.ytdlp import YtDlp

CHANNEL = "UC6JRqLH8tmhRoWB3Sl7ArVg"


class FakeYt(YtDlp):
    def __init__(self, pages):
        self.pages = pages
        self.urls = []

    def _run(self, args):
        url = args[-1]
        self.urls.append(url)
        return json.dumps(self.pages[url])


class ChannelTabsTest(unittest.TestCase):
    def test_channel_page_falls_back_to_uploads(self):
        chan = "https://www.youtube.com/@filmsbysav"
        uploads = "https://www.youtube.com/playlist?list=UU" + CHANNEL[2:]
        yt = FakeYt({
            chan: {"channel_id": CHANNEL, "entries": [
                {"_type": "playlist", "id": CHANNEL, "title": "Videos"},
                {"_type": "url", "id": CHANNEL, "title": "Shorts"}]},
            uploads: {"channel_id": CHANNEL, "entries": [
                {"id": "dQw4w9WgXcQ", "title": "Episode 1"}]},
        })
        listing = yt.playlist_entries(chan)
        self.assertEqual([e["id"] for e in listing["entries"]],
                         ["dQw4w9WgXcQ"])
        self.assertEqual(yt.urls, [chan, uploads])

    def test_playlist_skips_non_video_entries(self):
        url = "https://www.youtube.com/playlist?list=PLx"
        yt = FakeYt({url: {"entries": [
            {"id": CHANNEL, "title": "tab"},
            {"id": "abcdefghijk", "title": "Ep"}]}})
        self.assertEqual([e["id"] for e in yt.playlist_entries(url)["entries"]],
                         ["abcdefghijk"])


if __name__ == "__main__":
    unittest.main()

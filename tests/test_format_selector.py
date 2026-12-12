"""Audio-language preference in the default yt-dlp format selector.

Regression: Planet 9 S01E02 downloaded a German/Portuguese auto-dub
because plain `ba[ext=m4a]` ranks by bitrate and the dubs (129.505k)
edged out the English original (129.504k). The selector must prefer
the track YouTube marks "original (default)", then English, then
best available — original first so non-English-original series keep
their own language.
"""

import unittest

from indiearr.config import DEFAULT_FORMAT


class TestFormatSelector(unittest.TestCase):
    def setUp(self):
        self.alts = DEFAULT_FORMAT.split("/")

    def test_original_audio_first(self):
        self.assertIn("ba[format_note*=original][ext=m4a]", self.alts[0])

    def test_english_before_unfiltered(self):
        en = next(i for i, a in enumerate(self.alts)
                  if "ba[language^=en][ext=m4a]" in a)
        plain = next(i for i, a in enumerate(self.alts)
                     if a.endswith("+ba[ext=m4a]"))
        self.assertLess(en, plain)

    def test_no_unfiltered_audio_before_original_or_english(self):
        for alt in self.alts[:2]:
            self.assertTrue(
                "format_note*=original" in alt or "language^=en" in alt,
                alt)

    def test_fallbacks_preserved(self):
        # Single-audio / no-m4a / combined-format videos still resolve.
        self.assertTrue(any(a.endswith("+ba") for a in self.alts))
        self.assertEqual(self.alts[-1], "b")
        self.assertTrue(any("b[height<=1080][ext=mp4]" == a
                            for a in self.alts))

    def test_video_constraints_unchanged(self):
        for alt in self.alts:
            if alt.startswith("bv*"):
                self.assertIn("[height<=1080][vcodec^=avc]", alt)


if __name__ == "__main__":
    unittest.main()

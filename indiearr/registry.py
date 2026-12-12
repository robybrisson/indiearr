"""Registry: JSON state file of followed series and episode state.

A series pins its creator channel ID and every video ID seen —
never title alone, because same-name impostor series exist and
indexes conflate them.
"""

import json
import os
import re
import tempfile


def slugify(title):
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    return slug or "series"


class Registry:
    def __init__(self, path):
        self.path = path
        self.data = {"version": 1, "series": []}
        if path and os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                self.data = json.load(fh)

    def save(self):
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, indent=2, ensure_ascii=False)
                fh.write("\n")
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    @property
    def series(self):
        return self.data.setdefault("series", [])

    def find(self, key):
        """Find by slug, title (case-insensitive), or playlist URL."""
        key_low = (key or "").lower()
        for s in self.series:
            if s["id"] == key or s["title"].lower() == key_low \
                    or s.get("playlist_url") == key:
                return s
        return None

    def add_series(self, title, playlist_url, channel_id=None,
                   channel_name=None, aliases=None, default_season=1,
                   season_map=None, ignore_patterns=None,
                   ignore_video_ids=None, genres=None, plot=None,
                   year=None, order="playlist"):
        existing = self.find(playlist_url) or self.find(title)
        if existing:
            # Re-adding updates the follow options (channel pin,
            # ignore patterns, order...) but never episode state.
            # Unset options (None / empty) keep their existing values,
            # so a plain re-add can't wipe a channel pin or patterns.
            updates = {
                "title": title,
                "aliases": aliases,
                "playlist_url": playlist_url,
                "channel_id": channel_id,
                "channel_name": channel_name,
                "default_season": default_season,
                "season_map": season_map,
                "ignore_patterns": ignore_patterns,
                "ignore_video_ids": ignore_video_ids,
                "genres": genres,
                "plot": plot,
                "year": year,
                "order": order,
            }
            for key, value in updates.items():
                if value:
                    existing[key] = value
            return existing, False
        series = {
            "id": slugify(title),
            "title": title,
            "aliases": aliases or [],
            "playlist_url": playlist_url,
            "channel_id": channel_id,
            "channel_name": channel_name,
            "default_season": default_season,
            "season_map": season_map or [],
            "ignore_patterns": ignore_patterns or [],
            "ignore_video_ids": ignore_video_ids or [],
            "genres": genres or [],
            "plot": plot,
            "year": year,
            "order": order or "playlist",  # | "reversed" (newest-first)
            "episodes": {},   # video_id -> episode record
        }
        self.series.append(series)
        return series, True

    @staticmethod
    def diff(series, mapped):
        """Split mapped entries into (new_episodes, skipped, known)."""
        known = series.get("episodes") or {}
        new, skipped, seen = [], [], []
        for item in mapped:
            if item["kind"] != "episode":
                skipped.append(item)
            elif item["video_id"] in known and \
                    known[item["video_id"]].get("state") == "downloaded":
                seen.append(item)
            else:
                new.append(item)
        return new, skipped, seen

    @staticmethod
    def record(series, item, state, file=None, aired=None, plot=None):
        rec = series.setdefault("episodes", {}).setdefault(
            item["video_id"], {})
        rec.update({
            "season": item["season"],
            "episode": item["episode"],
            "title": item["title"],
            "raw_title": item["raw_title"],
            "state": state,
        })
        if file:
            rec["file"] = file
        if aired:
            rec["aired"] = aired
        if plot:
            rec["plot"] = plot
        return rec

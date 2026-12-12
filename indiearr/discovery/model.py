"""Normalized candidate records + cross-source dedupe/merge + store.

A candidate is one series as seen by one or more indexes. The same
title from two different creators is TWO candidates (impostor series
exist — two different "Bounty Hunters" — and indexes conflate them),
so identity is normalized title + creator, never title alone. When
creator is unknown on one side, a YouTube channel/video match or a
unique title match can still merge, but a title that maps to two
different known creators never merges across them.
"""

import json
import os
import re
import tempfile
import time
import unicodedata

# Fields merged across sources, richest value wins.
SCALAR_FIELDS = [
    "title", "creator", "creator_url", "youtube_playlist_url",
    "youtube_channel_url", "episode_count", "season_count", "views",
    "year", "poster_url", "plot", "language", "status",
    "runtime_minutes", "creator_subscribers",
]
LIST_FIELDS = ["genres", "youtube_video_urls"]


def normalize(text):
    """Lowercase, strip accents/punctuation/articles for matching."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    text = re.sub(r"^(the|a|an) ", "", text)
    return text


def _slug(text):
    # Keep non-Latin scripts (Korean/Chinese titles are common in
    # these indexes); normalize() would erase them to "".
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = re.sub(r"[^\w]+", "-", text, flags=re.UNICODE).strip("-")
    return text


def candidate_id(title, creator):
    base = _slug(title) or "series"
    if creator:
        return f"{base}--{_slug(creator)}"
    return base


def new_candidate(source, source_url, **fields):
    cand = {field: None for field in SCALAR_FIELDS}
    cand.update({field: [] for field in LIST_FIELDS})
    cand.update(fields)
    cand["sources"] = {source: {"url": source_url,
                                 "score": fields.get("source_score"),
                                 "position": fields.get("source_position"),
                                 "fetched_at": fields.get("fetched_at")
                                 or int(time.time())}}
    cand.pop("source_score", None)
    cand.pop("source_position", None)
    cand.pop("fetched_at", None)
    cand["id"] = candidate_id(cand.get("title"), cand.get("creator"))
    cand["episode_views"] = fields.get("episode_views") or []
    cand["score_breakdown"] = None
    cand["score"] = None
    cand["followed"] = False
    return cand


def _richer(field, current, incoming):
    """Pick the richer of two scalar values."""
    if incoming is None or incoming == "":
        return current
    if current is None or current == "":
        return incoming
    if field in ("episode_count", "season_count", "views",
                 "creator_subscribers"):
        return max(current, incoming)
    if field == "plot":
        return incoming if len(incoming) > len(current) else current
    if field == "title":
        # Prefer the version with real casing over ALL-CAPS/shouting.
        if current.isupper() and not incoming.isupper():
            return incoming
        return current
    return current


def merge_into(target, incoming):
    for field in SCALAR_FIELDS:
        target[field] = _richer(field, target.get(field),
                                incoming.get(field))
    for field in LIST_FIELDS:
        seen = {normalize(v) for v in target.get(field) or []}
        for value in incoming.get(field) or []:
            if normalize(value) not in seen:
                target.setdefault(field, []).append(value)
                seen.add(normalize(value))
    if len(incoming.get("episode_views") or []) > \
            len(target.get("episode_views") or []):
        target["episode_views"] = incoming["episode_views"]
    for source, info in (incoming.get("sources") or {}).items():
        target.setdefault("sources", {})[source] = info
    target["id"] = candidate_id(target.get("title"),
                                target.get("creator"))
    return target


def _channel_key(cand):
    url = cand.get("youtube_channel_url") or cand.get("creator_url") \
        or ""
    m = re.search(r"youtube\.com/(@[\w.\-]+|channel/[\w\-]+)", url)
    return m.group(1).lower() if m else None


def dedupe(candidates):
    """Merge records that describe the same series.

    Merge keys, strongest first: same YouTube channel + same
    normalized title; same normalized title + same normalized
    creator; same normalized title where one side has no creator and
    the title is unambiguous. Same title + two different known
    creators stays separate.
    """
    merged = []
    by_title = {}
    for cand in candidates:
        title_key = normalize(cand.get("title"))
        creator_key = normalize(cand.get("creator"))
        channel_key = _channel_key(cand)
        match = None
        for existing in by_title.get(title_key, []):
            ex_creator = normalize(existing.get("creator"))
            ex_channel = _channel_key(existing)
            if channel_key and ex_channel and \
                    channel_key == ex_channel:
                match = existing
                break
            if creator_key and ex_creator and \
                    creator_key == ex_creator:
                match = existing
                break
            if not creator_key or not ex_creator:
                # One side creator-less: merge only if this title
                # doesn't already split across known creators.
                known = {normalize(e.get("creator"))
                         for e in by_title[title_key]
                         if e.get("creator")}
                if len(known) <= 1:
                    match = existing
                    break
        if match is None:
            merged.append(cand)
            by_title.setdefault(title_key, []).append(cand)
        else:
            merge_into(match, cand)
    return merged


class CandidateStore:
    """JSON store of harvested candidates, beside the registry."""

    def __init__(self, path):
        self.path = path
        self.data = {"version": 1, "harvested_at": None,
                     "candidates": []}
        if path and os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                self.data = json.load(fh)

    @property
    def candidates(self):
        return self.data.setdefault("candidates", [])

    def replace(self, candidates):
        self.data["candidates"] = candidates
        self.data["harvested_at"] = int(time.time())
        self.save()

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

    def find(self, candidate_id_value):
        for cand in self.candidates:
            if cand.get("id") == candidate_id_value:
                return cand
        # Allow bare title-slug lookup when unambiguous.
        matches = [c for c in self.candidates
                   if c.get("id", "").split("--")[0]
                   == candidate_id_value]
        return matches[0] if len(matches) == 1 else None

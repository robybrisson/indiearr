"""Episode mapping: playlist entries -> seasons/episodes.

Rules (from DESIGN.md, learned from real series):
- Prologues/pilots -> Season 00 (pattern configurable per series).
- Compilations ("Complete Season 1", "Full Season", "All Episodes",
  movie cuts, marathons) are skipped — individual episodes are the
  library copies. A combined "Part 1" video is one episode, not a
  compilation.
- Spin-offs are excluded via per-series ignore patterns / video IDs.
- Release order = episode order, even when an episode is a prequel.
  Episodes are numbered sequentially per season in playlist order;
  explicit season hints in titles ("Season 2", "S02") select the
  season.
- The registry pins channel ID + video IDs, never title alone
  (same-name impostor series exist).
"""

import re

COMPILATION_PATTERNS = [
    r"\bcomplete\s+(season|series)\b",
    r"\bfull\s+(season|series|movie)\b",
    r"\ball\s+episodes\b",
    r"\bepisodes?\s+\d+\s*[-–—]\s*\d+\b",      # "Episodes 1-5"
    r"\bseason\s+\d+\s+(complete|full|movie|compilation)\b",
    r"\bcompilation\b",
    r"\bmarathon\b",
    r"\bmovie\s+cut\b",
    r"\bthe\s+movie\b.*\bcomplete\b",
]

DEFAULT_PROLOGUE_PATTERN = r"\b(prologue|pilot)\b"

SEASON_HINTS = [
    re.compile(r"\bS(\d{1,2})E\d{1,3}\b", re.I),
    re.compile(r"\bseason\s*(\d{1,2})\b", re.I),
]

# Descriptor segments that are not part of an episode title.
DESCRIPTOR_PATTERNS = [
    r"^\d{3,4}p$",
    r"^4k$",
    r"^hd$",
    r"^(sci-?fi|horror|comedy|drama|fantasy|thriller|action|animation|"
    r"animated|ai|web|short|film|series|movie|episode|episodes|"
    r"official|trailer|teaser)(\s+.*)?$",
    r"^season\s*\d+$",
    r"^s\d{1,2}e\d{1,3}$",
]


def _norm(text):
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def is_compilation(title):
    t = (title or "").lower()
    return any(re.search(p, t) for p in COMPILATION_PATTERNS)


def season_hint(title):
    for pat in SEASON_HINTS:
        m = pat.search(title or "")
        if m:
            return int(m.group(1))
    return None


def clean_title(raw_title, series_title=None, aliases=None):
    """Reduce a YouTube video title to an episode title.

    "PLANET NINE – Season 2 | Part 1 | Sci-Fi Series | 4K" -> "Part 1"
    "Planet 9 - Chapter 1" -> "Chapter 1"
    "Unanswered Oddities - Episode 7: Exercise" -> "Exercise"
    Falls back to the raw title when nothing meaningful remains.
    """
    title = (raw_title or "").strip()
    # Drop bracketed tags: [4K], (Official Trailer), etc.
    title = re.sub(r"\s+", " ", re.sub(r"[\[(][^\])]*[\])]", " ", title))
    segments = [s.strip(" \t-–—:·") for s in re.split(r"\||\s[-–—]\s|:", title)]
    segments = [s for s in segments if s]

    names = {_norm(series_title)} if series_title else set()
    names |= {_norm(a) for a in (aliases or [])}
    names.discard("")
    kept = []
    for seg in segments:
        low = seg.lower().strip()
        if _norm(seg) in names:
            continue
        # Strip a series-name prefix inside a segment:
        # "Planet 9 Chapter 7" -> "Chapter 7".
        for name in names:
            words = name.split()
            seg_words = seg.split()
            if len(seg_words) > len(words) and \
                    _norm(" ".join(seg_words[:len(words)])) == name:
                seg = " ".join(seg_words[len(words):]).strip(" -–—:|")
                low = seg.lower()
                break
        # Segment that is just the series title plus a season marker.
        if any(_norm(seg).startswith(n) for n in names) and \
                re.search(r"\bseason\s*\d+\b", low):
            continue
        if any(re.match(p, low) for p in DESCRIPTOR_PATTERNS):
            # Keep "Episode 7" / "Chapter 1" / "Episodes 8 & 9" style
            # segments: they are the title when nothing else exists.
            if re.match(r"^(episodes?|chapter|part)\s*\d+", low):
                kept.append(seg)
            continue
        kept.append(seg)

    # "Episode 7" + "Exercise" -> prefer the descriptive part.
    descriptive = [s for s in kept
                   if not re.match(r"^(episodes?|chapter|part)\s*\d+",
                                   s.lower())]
    if descriptive:
        # First descriptive segment wins: "The Awakening | Season 1
        # Finale" is "The Awakening". A "Part N" segment is meaningful
        # (Planet 9 S02E01 "Part 1") when what remains is just the
        # series-name segment.
        result = descriptive[0]
        part = [s for s in kept if re.match(r"^part\s*\d+$", s.lower())]
        if part and (_norm(result) in names or result == segments[0]):
            # "PLANET NINE – Season 2 | Part 1" -> "Part 1", not the
            # series-name segment that survived cleaning.
            result = part[0]
        return result.strip()
    if kept:
        return kept[0].strip()
    return title.strip()


def classify(entry, series):
    """Return (kind, season) for a playlist entry.

    kind: 'episode' | 'compilation' | 'ignored'
    """
    video_id = entry.get("id")
    title = entry.get("title") or ""
    if video_id in (series.get("ignore_video_ids") or []):
        return "ignored", None
    for pat in series.get("ignore_patterns") or []:
        if re.search(pat, title, re.I):
            return "ignored", None
    if is_compilation(title):
        return "compilation", None
    # Explicit per-series season map: list of [regex, season].
    for pat, season in series.get("season_map") or []:
        if re.search(pat, title, re.I):
            return "episode", int(season)
    prologue_pat = series.get("prologue_pattern", DEFAULT_PROLOGUE_PATTERN)
    if prologue_pat and re.search(prologue_pat, title, re.I):
        return "episode", 0
    hint = season_hint(title)
    if hint is not None:
        return "episode", hint
    return "episode", int(series.get("default_season", 1))


def looks_newest_first(entries):
    """Heuristic: explicit chapter/episode numbers mostly descending
    in playlist order -> playlist is probably newest-first."""
    numbers = []
    for e in entries:
        m = re.search(r"\b(?:chapter|episode|ep\.?|part)\s*(\d+)\b",
                      e.get("title") or "", re.I)
        if m:
            numbers.append(int(m.group(1)))
    if len(numbers) < 3:
        return False
    desc = sum(1 for a, b in zip(numbers, numbers[1:]) if b < a)
    asc = sum(1 for a, b in zip(numbers, numbers[1:]) if b > a)
    return desc > asc


def map_entries(entries, series, known=None):
    """Map playlist entries (release order) to episode assignments.

    known: existing registry episodes {video_id: {...}} — assignments
    for known video IDs are preserved (numbering never reshuffles),
    new episodes take the next free number in their season.
    Returns list of dicts: video_id, raw_title, title, kind, season,
    episode (None for non-episodes), is_new.
    """
    known = known or {}
    if series.get("order") == "reversed":
        # Creator playlists are often newest-first (Planet 9's is);
        # release order is the reverse of playlist order.
        entries = list(reversed(entries))
    used = {}
    for ep in known.values():
        if ep.get("season") is not None and ep.get("episode") is not None:
            used.setdefault(ep["season"], set()).add(ep["episode"])

    results = []
    for entry in entries:
        video_id = entry.get("id")
        kind, season = classify(entry, series)
        title = clean_title(entry.get("title"), series.get("title"),
                            series.get("aliases"))
        episode = None
        is_new = video_id not in known
        if kind == "episode":
            if not is_new and known[video_id].get("episode") is not None:
                season = known[video_id]["season"]
                episode = known[video_id]["episode"]
            else:
                taken = used.setdefault(season, set())
                episode = 1
                while episode in taken:
                    episode += 1
                taken.add(episode)
        results.append({
            "video_id": video_id,
            "raw_title": entry.get("title"),
            "title": title,
            "kind": kind,
            "season": season,
            "episode": episode,
            "is_new": is_new,
            "duration": entry.get("duration"),
            "thumbnail": entry.get("thumbnail"),
            "channel_id": entry.get("channel_id"),
        })
    return results

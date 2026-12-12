"""Adopt existing library files into the registry.

Series often enter the library by hand before Indiearr follows them.
Adoption matches mapped playlist episodes to files already on disk
(by SxxEyy in the filename) and records them as downloaded, so the
first sync grabs nothing already owned. Files are never modified.
"""

import os
import re

VIDEO_EXTENSIONS = (".mp4", ".mkv", ".avi", ".webm", ".m4v")

# Partial-download artifacts that must not count as owned episodes:
# yt-dlp format fragments (".f137.mp4"), merge temps, .part files.
PARTIAL_PATTERNS = [
    re.compile(r"\.f\d+\.[^.]+$", re.I),
    re.compile(r"\.temp\.[^.]+$", re.I),
    re.compile(r"\.part$", re.I),
    re.compile(r"\.ytdl$", re.I),
]

EPISODE_TAG = re.compile(r"\bS(\d{1,2})E(\d{1,3})\b", re.I)


def is_partial(filename):
    return any(p.search(filename) for p in PARTIAL_PATTERNS)


def scan_library(series_dir):
    """Return {(season, episode): relpath} for video files under a
    series folder. relpath is relative to the series folder's parent
    (i.e. includes the series folder name). Partial downloads are
    ignored; on duplicates the first (sorted) file wins."""
    found = {}
    if not os.path.isdir(series_dir):
        return found
    parent = os.path.dirname(os.path.abspath(series_dir))
    for dirpath, _dirnames, filenames in os.walk(series_dir):
        for name in sorted(filenames):
            if not name.lower().endswith(VIDEO_EXTENSIONS):
                continue
            if is_partial(name):
                continue
            m = EPISODE_TAG.search(name)
            if not m:
                continue
            key = (int(m.group(1)), int(m.group(2)))
            if key not in found:
                full = os.path.join(dirpath, name)
                found[key] = os.path.relpath(full, parent)
    return found


def scan_partials(series_dir):
    """{(season, episode)} with a partial-download artifact present.

    Sync skips these: something (another downloader, an interrupted
    grab) is already fetching that episode, and downloading over it
    would corrupt both copies."""
    found = set()
    if not os.path.isdir(series_dir):
        return found
    for dirpath, _dirnames, filenames in os.walk(series_dir):
        for name in filenames:
            if not is_partial(name):
                continue
            m = EPISODE_TAG.search(name)
            if m:
                found.add((int(m.group(1)), int(m.group(2))))
    return found


def match_adoption(mapped, on_disk, known=None):
    """Split mapped episodes against files on disk.

    mapped: map_entries() output. on_disk: scan_library() output.
    known: existing registry episodes {video_id: record}.
    Returns (adopt, already, missing, unmatched_files):
      adopt           mapped episodes with a file, not yet recorded
      already         mapped episodes already recorded downloaded
      missing         mapped episodes with no file on disk
      unmatched_files {(season, episode): relpath} with no mapped ep
    """
    known = known or {}
    adopt, already, missing = [], [], []
    matched_keys = set()
    for item in mapped:
        if item["kind"] != "episode":
            continue
        key = (item["season"], item["episode"])
        rec = known.get(item["video_id"]) or {}
        if rec.get("state") == "downloaded":
            already.append(item)
            matched_keys.add(key)
        elif key in on_disk:
            adopt.append((item, on_disk[key]))
            matched_keys.add(key)
        else:
            missing.append(item)
    unmatched = {k: v for k, v in on_disk.items()
                 if k not in matched_keys}
    return adopt, already, missing, unmatched

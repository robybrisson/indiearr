"""NFO generation, mirroring the hand-written Planet 9 NFOs.

Element structure matches Roby's library exactly:

  tvshow.nfo:        title, originaltitle, year, premiered, plot,
                     genre*, studio, lockdata
  episode .nfo:      title, season, episode, aired, plot, lockdata

lockdata=true is the point: without it Jellyfin re-identifies the
series against TMDB and Planet 9 becomes Knights of Sidonia.
"""

import os
import re
import urllib.request
from xml.sax.saxutils import escape

HEADER = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'


def _el(name, value, indent="  "):
    if value is None or value == "":
        return None
    return f"{indent}<{name}>{escape(str(value))}</{name}>"


def tvshow_nfo(title, plot=None, year=None, premiered=None,
               genres=None, studio=None):
    lines = [HEADER, "<tvshow>"]
    lines.append(_el("title", title))
    lines.append(_el("originaltitle", title))
    lines.append(_el("year", year))
    lines.append(_el("premiered", premiered))
    lines.append(_el("plot", plot))
    for genre in genres or []:
        lines.append(_el("genre", genre))
    lines.append(_el("studio", studio))
    lines.append(_el("lockdata", "true"))
    lines.append("</tvshow>")
    return "\n".join(l for l in lines if l) + "\n"


def episode_nfo(title, season, episode, aired=None, plot=None):
    lines = [HEADER, "<episodedetails>"]
    lines.append(_el("title", title))
    lines.append(_el("season", season))
    lines.append(_el("episode", episode))
    lines.append(_el("aired", aired))
    lines.append(_el("plot", plot))
    lines.append(_el("lockdata", "true"))
    lines.append("</episodedetails>")
    return "\n".join(l for l in lines if l) + "\n"


def clean_plot(description, limit=600):
    """First meaningful paragraph of a video description, trimmed.
    Drops link/hashtag boilerplate lines."""
    if not description:
        return None
    lines = []
    for line in description.splitlines():
        line = line.strip()
        if not line:
            if lines:
                break
            continue
        if re.match(r"^(https?://|#|subscribe|follow|watch more|"
                    r"chapters?:|timestamps?:|\d{1,2}:\d{2})", line, re.I):
            continue
        lines.append(line)
    plot = " ".join(lines).strip()
    plot = re.sub(r"#\w+", "", plot).strip()
    plot = re.sub(r"\s+", " ", plot)
    if len(plot) > limit:
        plot = plot[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return plot or None


def write_if_missing(path, content):
    if os.path.exists(path):
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    return True


def save_artwork(series_dir, thumbnail_url):
    """poster.jpg + fanart.jpg from an episode thumbnail, if missing.
    Returns list of files written. Best-effort: artwork failure must
    never block an episode grab."""
    if not thumbnail_url:
        return []
    targets = [os.path.join(series_dir, "poster.jpg"),
               os.path.join(series_dir, "fanart.jpg")]
    missing = [t for t in targets if not os.path.exists(t)]
    if not missing:
        return []
    try:
        req = urllib.request.Request(
            thumbnail_url, headers={"User-Agent": "Indiearr/0.1"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read()
    except Exception:
        return []
    if not data.startswith(b"\xff\xd8"):   # not a JPEG; skip rather
        return []                          # than mislabel the file
    written = []
    for target in missing:
        with open(target, "wb") as fh:
            fh.write(data)
        written.append(target)
    return written

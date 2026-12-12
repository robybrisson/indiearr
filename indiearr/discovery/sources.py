"""Harvesters for the indie-series indexes.

No index exposes a public API (verified 2026-12-12). What they do
expose, generously, is schema.org JSON-LD and sitemaps, with
robots.txt that explicitly welcomes AI assistants. Harvesting is
therefore: sitemap/listing first (one polite fetch gets the whole
catalogue skeleton), detail pages only where they add real metadata
and only up to a configurable cap, everything cached.

Sources:
- aimoviectrl.com — /series/ listing tiles carry curation score
  (0-100), episode count, genres, creator, poster for ~3.5k series
  in ONE fetch. Detail pages add total/per-episode views, score
  sub-components, channel URL, status, runtime.
- theaiflix.com (AIFLIX) — /ai/series JSON-LD ItemList is their
  ranked series list; /title/<slug> detail JSON-LD (TVSeries) has
  creator, genres, episodes, year, embed video. Movies and vertical
  micro-dramas are separate types/keywords and are filtered out.
- rembox.app — small curated catalogue; sitemap /title/ pages with
  rich TVSeries JSON-LD including per-episode video URLs.
- glu.tv — per-video /f/ pages (VideoObject JSON-LD), no series
  grouping; episodes are grouped by cleaned series title. Weakest
  signal, micro-drama heavy; harvested last and capped hardest.
"""

import html as html_lib
import json
import re
import urllib.parse

from .http import FetchError
from .model import new_candidate, normalize

# ------------------------------------------------------------------
# generic helpers
# ------------------------------------------------------------------

_LD_RE = re.compile(
    r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>',
    re.S | re.I)


def json_ld_nodes(page_html):
    """All JSON-LD nodes on a page, @graph flattened."""
    nodes = []
    for match in _LD_RE.finditer(page_html or ""):
        try:
            data = json.loads(match.group(1).strip())
        except ValueError:
            continue
        if isinstance(data, list):
            nodes.extend(n for n in data if isinstance(n, dict))
        elif isinstance(data, dict):
            graph = data.get("@graph")
            if isinstance(graph, list):
                nodes.extend(n for n in graph if isinstance(n, dict))
            else:
                nodes.append(data)
    return nodes


def page_text(page_html):
    text = re.sub(r"<script.*?</script>", " ", page_html or "",
                  flags=re.S | re.I)
    text = re.sub(r"<style.*?</style>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()


def parse_count(text):
    """'46.5M' / '801K' / '1,234' / '100k+' -> int, else None."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return int(text)
    m = re.search(r"([\d][\d,]*\.?\d*)\s*([KMB])?", str(text), re.I)
    if not m:
        return None
    value = float(m.group(1).replace(",", ""))
    mult = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}.get(
        (m.group(2) or "").lower(), 1)
    return int(value * mult)


def youtube_video_url(ref):
    """Normalize embed/watch/youtu.be refs to a watch URL."""
    if not ref:
        return None
    m = re.search(r"(?:youtube\.com/(?:watch\?v=|embed/|shorts/)|"
                  r"youtu\.be/)([\w\-]{6,})", ref)
    return f"https://www.youtube.com/watch?v={m.group(1)}" if m else None


def youtube_channel_url(ref):
    if not ref:
        return None
    m = re.search(r"youtube\.com/(@[\w.\-]+|channel/[\w\-]+)", ref)
    return f"https://www.youtube.com/{m.group(1)}" if m else None


def sitemap_urls(xml_text):
    return [html_lib.unescape(u) for u in
            re.findall(r"<loc>([^<]+)</loc>", xml_text or "")]


def _creator_fields(node):
    creator = node.get("creator") or node.get("author") or {}
    if isinstance(creator, list):
        creator = creator[0] if creator else {}
    if isinstance(creator, str):
        return creator, None
    return creator.get("name"), creator.get("url")


def _image_url(node):
    image = node.get("image") or node.get("thumbnailUrl")
    if isinstance(image, list):
        image = image[0] if image else None
    if isinstance(image, dict):
        image = image.get("url")
    return image


def _genres(node):
    genre = node.get("genre") or []
    if isinstance(genre, str):
        genre = [g.strip() for g in genre.split(",")]
    return [g for g in genre if g]


def candidate_from_tvseries(node, source, source_url, **extra):
    """Shared TVSeries JSON-LD -> candidate mapping."""
    creator, creator_url = _creator_fields(node)
    videos = []
    for ep in node.get("episode") or []:
        if isinstance(ep, dict):
            video = ep.get("video") or {}
            url = youtube_video_url(
                video.get("embedUrl") or video.get("url")
                or ep.get("url"))
            if url:
                videos.append(url)
    year = None
    published = str(node.get("datePublished") or "")
    m = re.search(r"(19|20)\d\d", published)
    if m:
        year = int(m.group(0))
    fields = dict(
        title=node.get("name"),
        creator=creator,
        creator_url=creator_url,
        youtube_channel_url=youtube_channel_url(creator_url),
        episode_count=node.get("numberOfEpisodes"),
        season_count=node.get("numberOfSeasons"),
        genres=_genres(node),
        year=year,
        poster_url=_image_url(node),
        plot=(node.get("description") or "").strip() or None,
        language=node.get("inLanguage"),
        youtube_video_urls=videos,
    )
    fields.update({k: v for k, v in extra.items() if v is not None})
    return new_candidate(source, source_url, **fields)


# ------------------------------------------------------------------
# aimoviectrl
# ------------------------------------------------------------------

AMC_BASE = "https://aimoviectrl.com"

_TILE_RE = re.compile(
    r'<div class="tile"[^>]*data-genres="(?P<genres>[^"]*)"[^>]*'
    r'data-eps="(?P<eps>\d+)"[^>]*data-run="(?P<run>[^"]*)"[^>]*'
    r'data-lang="(?P<lang>[^"]*)"[^>]*data-score="(?P<score>[\d.]+)"'
    r'[^>]*data-slug="(?P<slug>[^"]+)"[^>]*>(?P<body>.*?)'
    r'<span class="creator"[^>]*>(?P<creator>[^<]*)</span>',
    re.S)


def parse_amc_listing(page_html):
    """aimoviectrl /series/ tiles -> candidates (one fetch, whole
    catalogue skeleton incl. curation score)."""
    candidates = []
    for position, m in enumerate(_TILE_RE.finditer(page_html), 1):
        body = m.group("body")
        title_m = re.search(r'<span class="title"[^>]*>([^<]+)</span>',
                            body)
        poster_m = re.search(r'<img src="([^"]+)"', body)
        genres = [g.strip().title() for g in
                  m.group("genres").split(",") if g.strip()]
        candidates.append(new_candidate(
            "aimoviectrl",
            f"{AMC_BASE}/series/{m.group('slug')}/",
            title=html_lib.unescape(title_m.group(1)).strip()
            if title_m else m.group("slug"),
            creator=html_lib.unescape(m.group("creator")).strip()
            or None,
            episode_count=int(m.group("eps")),
            genres=genres,
            language=m.group("lang") or None,
            status=m.group("run") or None,
            poster_url=poster_m.group(1) if poster_m else None,
            source_score=float(m.group("score")),
            source_position=position,
        ))
    return candidates


def parse_amc_detail(page_html, source_url):
    """aimoviectrl series page: TVSeries JSON-LD + score/views text."""
    node = next((n for n in json_ld_nodes(page_html)
                 if n.get("@type") == "TVSeries"), None)
    if not node:
        return None
    text = page_text(page_html)
    extra = {}
    m = re.search(r"CURATION SCORE\s+(\d+(?:\.\d+)?)", text)
    if m:
        extra["source_score"] = float(m.group(1))
    m = re.search(r"TOTAL VIEWS\s+([\d.,]+[KMB]?)", text)
    if m:
        extra["views"] = parse_count(m.group(1))
    m = re.search(r"RUNTIME\s+(\d+)\s*min", text)
    if m:
        extra["runtime_minutes"] = int(m.group(1))
    m = re.search(r"\b(RUNNING|COMPLETE|COMPLETED|ENDED|HIATUS)\b\s*·",
                  text)
    if m:
        extra["status"] = m.group(1).lower()
    # Per-episode views: "... 18 Nov 2025 801K views" in episode list.
    episode_views = [parse_count(v) for v in re.findall(
        r"\d{1,2} \w{3} \d{4}\s+([\d.,]+[KMB]?)\s+views", text)]
    episode_views = [v for v in episode_views if v]
    if episode_views:
        extra["episode_views"] = episode_views
    channel = youtube_channel_url(page_html)
    cand = candidate_from_tvseries(node, "aimoviectrl", source_url,
                                   **extra)
    if channel and not cand.get("youtube_channel_url"):
        cand["youtube_channel_url"] = channel
    watch = youtube_video_url(page_html)
    if watch and watch not in cand["youtube_video_urls"]:
        cand["youtube_video_urls"].append(watch)
    return cand


def harvest_aimoviectrl(fetcher, detail_cap=60, progress=None):
    listing = fetcher.get(f"{AMC_BASE}/series/")
    candidates = parse_amc_listing(listing)
    if progress:
        progress(f"aimoviectrl: {len(candidates)} series in listing")
    # Enrich the highest-scored with detail pages (views, channel,
    # per-episode views) — bounded and polite.
    ranked = sorted(candidates,
                    key=lambda c: -(c["sources"]["aimoviectrl"]
                                    .get("score") or 0))
    enriched = {}
    for cand in ranked[:detail_cap]:
        url = cand["sources"]["aimoviectrl"]["url"]
        try:
            detail = parse_amc_detail(fetcher.get(url), url)
        except FetchError:
            continue
        if detail:
            enriched[url] = detail
    if enriched:
        from .model import merge_into
        for cand in candidates:
            detail = enriched.get(cand["sources"]["aimoviectrl"]["url"])
            if detail:
                # Keep listing position/score; detail adds the rest.
                position = cand["sources"]["aimoviectrl"].get("position")
                merge_into(cand, detail)
                cand["sources"]["aimoviectrl"]["position"] = position
    return candidates


# ------------------------------------------------------------------
# AIFLIX
# ------------------------------------------------------------------

AIFLIX_BASE = "https://theaiflix.com"


def parse_aiflix_listing(page_html):
    """Ranked series slugs from the /ai/series ItemList JSON-LD."""
    for node in json_ld_nodes(page_html):
        main = node.get("mainEntity") or {}
        if main.get("@type") == "ItemList":
            items = []
            for item in main.get("itemListElement") or []:
                if isinstance(item, dict) and item.get("url"):
                    items.append((item.get("position"), item["url"],
                                  item.get("name")))
            return items
    return []


def parse_aiflix_detail(page_html, source_url):
    node = next((n for n in json_ld_nodes(page_html)
                 if n.get("@type") == "TVSeries"), None)
    if not node:
        return None  # movie / micro-drama / other type: not a series
    keywords = str(node.get("keywords") or "").lower()
    if "micro" in keywords and "series" not in keywords:
        return None
    extra = {}
    video_node = next((n for n in json_ld_nodes(page_html)
                       if n.get("@type") == "VideoObject"), None)
    cand = candidate_from_tvseries(node, "aiflix", source_url, **extra)
    if video_node:
        watch = youtube_video_url(video_node.get("embedUrl"))
        if watch and watch not in cand["youtube_video_urls"]:
            cand["youtube_video_urls"].append(watch)
        duration = str(video_node.get("duration") or "")
        m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", duration)
        if m:
            minutes = int(m.group(1) or 0) * 60 + int(m.group(2) or 0)
            if minutes:
                cand["runtime_minutes"] = minutes
    return cand


def harvest_aiflix(fetcher, detail_cap=120, progress=None):
    listing = fetcher.get(f"{AIFLIX_BASE}/ai/series")
    items = parse_aiflix_listing(listing)
    if progress:
        progress(f"aiflix: {len(items)} series in ranked list, "
                 f"fetching top {min(detail_cap, len(items))} details")
    candidates = []
    for position, url, _name in items[:detail_cap]:
        try:
            cand = parse_aiflix_detail(fetcher.get(url), url)
        except FetchError:
            continue
        if cand:
            cand["sources"]["aiflix"]["position"] = position
            candidates.append(cand)
    return candidates


# ------------------------------------------------------------------
# Rembox
# ------------------------------------------------------------------

REMBOX_BASE = "https://rembox.app"


def parse_rembox_detail(page_html, source_url):
    node = next((n for n in json_ld_nodes(page_html)
                 if n.get("@type") == "TVSeries"), None)
    if not node:
        return None
    cand = candidate_from_tvseries(node, "rembox", source_url)
    # Episode durations give a typical runtime.
    durations = []
    for ep in node.get("episode") or []:
        video = (ep or {}).get("video") or {}
        m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?",
                     str(video.get("duration") or ""))
        if m:
            durations.append(int(m.group(1) or 0) * 60
                             + int(m.group(2) or 0))
    durations = [d for d in durations if d]
    if durations:
        cand["runtime_minutes"] = sorted(durations)[len(durations) // 2]
    return cand


def harvest_rembox(fetcher, detail_cap=259, progress=None):
    sitemap = fetcher.get(f"{REMBOX_BASE}/sitemap.xml")
    urls = [u for u in sitemap_urls(sitemap) if "/title/" in u]
    if progress:
        progress(f"rembox: {len(urls)} titles in sitemap, "
                 f"fetching up to {detail_cap}")
    candidates = []
    for url in urls[:detail_cap]:
        try:
            cand = parse_rembox_detail(fetcher.get(url), url)
        except FetchError:
            continue
        if cand:  # TVSeries only; films/ads skipped
            candidates.append(cand)
    return candidates


# ------------------------------------------------------------------
# glu.tv
# ------------------------------------------------------------------

GLU_BASE = "https://glu.tv"

_EPISODE_SUFFIX_RE = re.compile(
    r"[\s\-–—|:]+(?:episode|ep\.?|chapter|part)\s*\d+.*$", re.I)


def glu_series_title(video_title):
    """'THE TENDER TRAP — EPISODE 5 | AI GL SERIES 2026' ->
    'The Tender Trap'. Returns None if no episode marker."""
    if not re.search(r"\b(episode|ep\.?|chapter|part)\s*\d+",
                     video_title or "", re.I):
        return None
    title = _EPISODE_SUFFIX_RE.sub("", video_title).strip(" -–—|:")
    title = re.sub(r"\s+", " ", title)
    if title.isupper():
        title = title.title()
    return title or None


def parse_glu_detail(page_html, source_url):
    for node in json_ld_nodes(page_html):
        main = node.get("mainEntity") or {}
        if isinstance(main, dict) and \
                main.get("@type") == "VideoObject":
            return main
        if node.get("@type") == "VideoObject":
            return node
    return None


def harvest_glu(fetcher, detail_cap=200, progress=None):
    sitemap = fetcher.get(f"{GLU_BASE}/sitemap.xml")
    urls = [u for u in sitemap_urls(sitemap)
            if re.match(r"https://glu\.tv/f/", u)]
    if progress:
        progress(f"glu.tv: {len(urls)} videos in sitemap, "
                 f"fetching up to {detail_cap}")
    grouped = {}
    for url in urls[:detail_cap]:
        try:
            video = parse_glu_detail(fetcher.get(url), url)
        except FetchError:
            continue
        if not video:
            continue
        series_title = glu_series_title(video.get("name"))
        if not series_title:
            continue
        creator, creator_url = _creator_fields(video)
        watch = youtube_video_url(video.get("embedUrl")
                                  or video.get("@id"))
        key = (normalize(series_title), normalize(creator))
        cand = grouped.get(key)
        if cand is None:
            cand = new_candidate(
                "glu", url, title=series_title, creator=creator,
                creator_url=creator_url,
                youtube_channel_url=youtube_channel_url(creator_url),
                genres=_genres(video), poster_url=_image_url(video),
                plot=(video.get("description") or "").strip() or None,
                language=video.get("inLanguage"),
                episode_count=0)
            grouped[key] = cand
        cand["episode_count"] = (cand.get("episode_count") or 0) + 1
        if watch and watch not in cand["youtube_video_urls"]:
            cand["youtube_video_urls"].append(watch)
    return list(grouped.values())


# ------------------------------------------------------------------
# registry of sources
# ------------------------------------------------------------------

SOURCES = {
    "aimoviectrl": harvest_aimoviectrl,
    "aiflix": harvest_aiflix,
    "rembox": harvest_rembox,
    "glu": harvest_glu,
}

# Default per-source detail-page caps for a full harvest. Listings
# are one fetch each; details are where politeness matters.
DEFAULT_CAPS = {"aimoviectrl": 60, "aiflix": 50, "rembox": 259,
                "glu": 200}


def harvest(fetcher, sources=None, caps=None, progress=None):
    """Harvest the named sources (default: all). Returns
    (candidates, errors) with per-source failures isolated."""
    caps = {**DEFAULT_CAPS, **(caps or {})}
    candidates, errors = [], {}
    for name in sources or list(SOURCES):
        if name not in SOURCES:
            errors[name] = "unknown source"
            continue
        try:
            found = SOURCES[name](fetcher, detail_cap=caps[name],
                                  progress=progress)
            candidates.extend(found)
            if progress:
                progress(f"{name}: {len(found)} candidates")
        except FetchError as exc:
            errors[name] = str(exc)
    _enrich_cross_source(fetcher, candidates, progress=progress)
    return candidates, errors


def _enrich_cross_source(fetcher, candidates, cap=100,
                         progress=None):
    """Detail-enrich aimoviectrl candidates that another index also
    lists. Cross-source presence is a quality signal, but listing
    tiles carry no views — without this pass a series like
    Chronicles of Bone (curation rank ~1000, 46M views) ranks on
    half its data while enriched obscurities rank on all of theirs.
    """
    from .model import merge_into
    other_titles = {normalize(c.get("title")) for c in candidates
                    if "aimoviectrl" not in (c.get("sources") or {})}
    targets = [c for c in candidates
               if "aimoviectrl" in (c.get("sources") or {})
               and normalize(c.get("title")) in other_titles
               and not c.get("views")]
    if progress and targets:
        progress(f"aimoviectrl: enriching {min(len(targets), cap)} "
                 "cross-source candidates")
    for cand in targets[:cap]:
        url = cand["sources"]["aimoviectrl"]["url"]
        try:
            detail = parse_amc_detail(fetcher.get(url), url)
        except FetchError:
            continue
        if detail:
            position = cand["sources"]["aimoviectrl"].get("position")
            merge_into(cand, detail)
            cand["sources"]["aimoviectrl"]["position"] = position

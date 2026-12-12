"""Transparent quality ranking for discovery candidates.

Raw view count ranks junk first (micro-dramas and one viral spike
beat real series), so the score is built from the signals that
actually separated good series in practice, each shown in the
breakdown — never a black box:

- source curation score (aimoviectrl's 0-100, built from view
  velocity / retention / engagement / runtime / cadence)
- cross-source presence (indexes independently listing a series is
  a real signal; curated Rembox counts extra)
- episode depth (finished seasons / a real run of episodes)
- per-episode view consistency (median episode views, and how
  little they collapse after episode 1 — retention, not spike)
- audience size (total views, log-scaled so it can't dominate)
- runtime sanity (real episodes, not 60-second verticals)
- creator track record (subscribers when known)

Junk filters run before ranking: vertical micro-drama patterns,
single-episode wonders below the episode threshold, and titles that
are obviously compilations/trailers. Thresholds are configurable.
"""

import math
import re
import statistics

DEFAULT_THRESHOLDS = {
    "min_episodes": 2,          # single-episode wonders filtered
    "min_runtime_minutes": 2,   # below this = shorts/verticals
    "min_score": 0,
}

_MICRO_DRAMA_RE = re.compile(
    r"\b(ceo|billionaire|alpha|mafia|contract marriage|"
    r"pregnant by|my husband|divorce|revenge marriage|"
    r"vertical|micro.?drama|reelshort|dramabox)\b", re.I)
_JUNK_TITLE_RE = re.compile(
    r"\b(trailer|teaser|compilation|full movie|complete season|"
    r"all episodes|marathon)\b", re.I)

# Weights sum to 100 when every signal is present. Missing signals
# score 0 for their slice but are reported as "no data" so a thin
# record is visibly thin rather than silently punished or boosted.
WEIGHTS = {
    "curation": 30,
    "cross_source": 15,
    "episode_depth": 15,
    "view_consistency": 15,
    "audience": 10,
    "runtime": 10,
    "creator": 5,
}


def junk_reason(cand, thresholds=None):
    """None if the candidate passes, else a human-readable reason."""
    th = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    title = cand.get("title") or ""
    genres = " ".join(cand.get("genres") or [])
    if _MICRO_DRAMA_RE.search(title) or \
            _MICRO_DRAMA_RE.search(genres):
        return "micro-drama pattern"
    if _JUNK_TITLE_RE.search(title):
        return "compilation/trailer title"
    episodes = cand.get("episode_count")
    if episodes is not None and episodes < th["min_episodes"]:
        return f"only {episodes} episode(s)"
    runtime = cand.get("runtime_minutes")
    if runtime is not None and runtime < th["min_runtime_minutes"]:
        return f"runtime {runtime}min (shorts/verticals)"
    return None


def _log_scale(value, floor, ceiling):
    """0..1 log-scaled between floor and ceiling."""
    if not value or value <= floor:
        return 0.0
    if value >= ceiling:
        return 1.0
    return (math.log10(value) - math.log10(floor)) / \
        (math.log10(ceiling) - math.log10(floor))


def score_candidate(cand):
    """Return (score 0-100, breakdown dict). Breakdown entries:
    {points, max, detail} — detail says what the data actually was."""
    breakdown = {}

    # Source curation score (aimoviectrl 0-100).
    curation = None
    for info in (cand.get("sources") or {}).values():
        if info.get("score") is not None:
            curation = max(curation or 0, info["score"])
    if curation is not None:
        points = WEIGHTS["curation"] * min(curation, 100) / 100
        detail = f"source curation {curation:.0f}/100"
    else:
        points, detail = 0.0, "no data"
    breakdown["curation"] = {"points": round(points, 1),
                             "max": WEIGHTS["curation"],
                             "detail": detail}

    # Cross-source presence. Rembox is hand-curated, counts double.
    sources = set((cand.get("sources") or {}).keys())
    presence = len(sources) + (1 if "rembox" in sources else 0)
    points = WEIGHTS["cross_source"] * min(presence, 4) / 4
    breakdown["cross_source"] = {
        "points": round(points, 1), "max": WEIGHTS["cross_source"],
        "detail": f"listed by {', '.join(sorted(sources)) or 'none'}"}

    # Episode depth: a finished run beats a pilot. 8+ episodes full.
    episodes = cand.get("episode_count")
    if episodes:
        points = WEIGHTS["episode_depth"] * min(episodes, 8) / 8
        detail = f"{episodes} episodes"
        if (cand.get("status") or "") in ("complete", "completed",
                                          "ended"):
            detail += ", complete"
    else:
        points, detail = 0.0, "no data"
    breakdown["episode_depth"] = {
        "points": round(points, 1), "max": WEIGHTS["episode_depth"],
        "detail": detail}

    # Per-episode view consistency: median views (log) tempered by
    # retention (median vs first-episode views).
    ep_views = [v for v in cand.get("episode_views") or [] if v]
    if len(ep_views) >= 2:
        median = statistics.median(ep_views)
        scale = _log_scale(median, 1_000, 5_000_000)
        first = ep_views[0]
        retention = min(median / first, 1.0) if first else 0
        points = WEIGHTS["view_consistency"] * scale * \
            (0.5 + 0.5 * retention)
        detail = (f"median {median:,.0f} views/ep, "
                  f"retention {retention:.0%}")
    elif ep_views:
        points = WEIGHTS["view_consistency"] * \
            _log_scale(ep_views[0], 1_000, 5_000_000) * 0.5
        detail = f"one episode view count ({ep_views[0]:,})"
    else:
        points, detail = 0.0, "no data"
    breakdown["view_consistency"] = {
        "points": round(points, 1),
        "max": WEIGHTS["view_consistency"], "detail": detail}

    # Audience: total views, log-scaled, capped influence.
    views = cand.get("views")
    if views:
        points = WEIGHTS["audience"] * _log_scale(views, 10_000,
                                                  100_000_000)
        detail = f"{views:,} total views"
    else:
        points, detail = 0.0, "no data"
    breakdown["audience"] = {"points": round(points, 1),
                             "max": WEIGHTS["audience"],
                             "detail": detail}

    # Runtime sanity: 8-45 min is the real-episode band.
    runtime = cand.get("runtime_minutes")
    if runtime:
        if 8 <= runtime <= 45:
            frac = 1.0
        elif runtime < 8:
            frac = runtime / 8
        else:
            frac = max(0.3, 45 / runtime)
        points = WEIGHTS["runtime"] * frac
        detail = f"~{runtime} min episodes"
    else:
        points, detail = 0.0, "no data"
    breakdown["runtime"] = {"points": round(points, 1),
                            "max": WEIGHTS["runtime"],
                            "detail": detail}

    # Creator track record.
    subs = cand.get("creator_subscribers")
    if subs:
        points = WEIGHTS["creator"] * _log_scale(subs, 1_000,
                                                 2_000_000)
        detail = f"{subs:,} subscribers"
    else:
        points, detail = 0.0, "no data"
    breakdown["creator"] = {"points": round(points, 1),
                            "max": WEIGHTS["creator"],
                            "detail": detail}

    total = round(sum(b["points"] for b in breakdown.values()), 1)
    return total, breakdown


def rank(candidates, thresholds=None, include_junk=False):
    """Score, filter, sort. Mutates candidates with score/breakdown/
    junk_reason. Returns ranked list (junk last if included)."""
    th = {**DEFAULT_THRESHOLDS, **(thresholds or {})}
    kept, junk = [], []
    for cand in candidates:
        cand["score"], cand["score_breakdown"] = score_candidate(cand)
        cand["junk_reason"] = junk_reason(cand, th)
        if cand["junk_reason"] or cand["score"] < th["min_score"]:
            junk.append(cand)
        else:
            kept.append(cand)
    kept.sort(key=lambda c: -c["score"])
    junk.sort(key=lambda c: -c["score"])
    return kept + junk if include_junk else kept

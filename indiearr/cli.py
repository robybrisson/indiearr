"""Indiearr CLI: add / sync / adopt / list / status /
harvest / discover / follow / serve."""

import argparse
import json
import os
import sys

from . import __version__
from .adopt import match_adoption, scan_library, scan_partials
from .config import load_config
from .jellyfin import Jellyfin, JellyfinError
from .mapping import looks_newest_first, map_entries
from .nfo import clean_plot, episode_nfo, save_artwork, tvshow_nfo, \
    write_if_missing
from .registry import Registry
from .api import IndiearrService, mark_followed, serve
from .discovery import CandidateStore, PoliteFetcher, dedupe, \
    harvest as harvest_sources, rank
from .discovery.sources import SOURCES
from .ytdlp import YtDlp, YtDlpError, dominant_channel, \
    is_unavailable_error


def _ytdlp(config):
    return YtDlp(config["ytdlp_path"], config.get("format"))


def episode_relpath(series_title, season, episode):
    return os.path.join(
        series_title, f"Season {season:02d}",
        f"{series_title} - S{season:02d}E{episode:02d}.mp4")


def cmd_add(args, config, registry):
    yt = _ytdlp(config)
    listing = yt.playlist_entries(args.playlist_url)
    entries = listing["entries"]
    if not entries:
        print("No entries found at that URL.", file=sys.stderr)
        return 1
    title = args.title or listing.get("title") or "Untitled Series"
    season_map = []
    for spec in args.season_map or []:
        if "=" not in spec:
            print(f"--season-map expects REGEX=SEASON, got {spec!r}",
                  file=sys.stderr)
            return 2
        pattern, season = spec.rsplit("=", 1)
        season_map.append([pattern, int(season)])
    # Pin the creator channel (majority uploader), never the playlist
    # owner — fan-made playlists would pin the wrong channel and the
    # foreign-channel guard would then skip every real episode.
    channel_id, channel_name = dominant_channel(entries)
    if not channel_id:
        channel_id = listing.get("channel_id")
        channel_name = listing.get("channel")
    series, created = registry.add_series(
        title=title,
        playlist_url=args.playlist_url,
        channel_id=channel_id,
        channel_name=channel_name,
        aliases=args.alias or [],
        default_season=args.default_season,
        season_map=season_map,
        ignore_patterns=args.ignore_pattern or [],
        ignore_video_ids=args.ignore_video or [],
        genres=args.genre or [],
        plot=args.plot,
        year=args.year,
        order="reversed" if args.reverse else None,
    )
    registry.save()
    mapped = map_entries(entries, series, series.get("episodes"))
    eps = [m for m in mapped if m["kind"] == "episode"]
    skipped = [m for m in mapped if m["kind"] != "episode"]
    print(f"{'Added' if created else 'Already following'}: "
          f"{series['title']} ({series['id']})")
    print(f"  channel: {channel_name} [{channel_id}]")
    print(f"  playlist entries: {len(entries)}  episodes: {len(eps)}  "
          f"skipped: {len(skipped)}")
    for m in skipped:
        print(f"  skip ({m['kind']}): {m['raw_title']}")
    if not args.reverse and looks_newest_first(entries):
        print("  NOTE: episode numbers descend in playlist order — "
              "this playlist looks newest-first. Re-add with --reverse "
              "if numbering comes out backwards (check sync --dry-run).")
    print("Run `indiearr sync` to grab episodes.")
    return 0


def _sync_series(args, config, registry, series):
    yt = _ytdlp(config)
    listing = yt.playlist_entries(series["playlist_url"])
    entries = listing["entries"]

    # Pin: never grab another channel's uploads from a shared playlist.
    pinned = series.get("channel_id")
    if pinned:
        foreign = [e for e in entries
                   if e.get("channel_id") and e["channel_id"] != pinned]
        for e in foreign:
            print(f"  skip (foreign channel {e['channel_id']}): {e['title']}")
        entries = [e for e in entries
                   if not e.get("channel_id") or e["channel_id"] == pinned]

    mapped = map_entries(entries, series, series.get("episodes"))
    new, skipped, seen = Registry.diff(series, mapped)
    print(f"{series['title']}: {len(seen)} in library, "
          f"{len(new)} new, {len(skipped)} skipped")
    for m in skipped:
        print(f"  skip ({m['kind']}): {m['raw_title']}")

    library_root = config.get("library_root")
    # Files already on disk (added by hand, or a lost registry) are
    # adopted, never re-downloaded over.
    on_disk = scan_library(os.path.join(library_root, series["title"])) \
        if library_root else {}
    partials = scan_partials(os.path.join(library_root, series["title"])) \
        if library_root else set()
    grabbed = 0
    first_thumbnail = None
    for m in new:
        rel = episode_relpath(series["title"], m["season"], m["episode"])
        label = f"S{m['season']:02d}E{m['episode']:02d} {m['title']}"
        existing = on_disk.get((m["season"], m["episode"]))
        if existing:
            if args.dry_run:
                print(f"  would adopt {label} <- {existing}")
            else:
                print(f"  adopting existing {label} <- {existing}")
                Registry.record(series, m, "downloaded", file=existing)
                registry.save()
            continue
        if (m["season"], m["episode"]) in partials:
            print(f"  skip {label}: partial download already in "
                  f"progress in library folder")
            continue
        if args.dry_run:
            print(f"  would grab {label} -> {rel}  [{m['video_id']}]")
            continue
        if not library_root:
            print("library_root not configured; cannot download.",
                  file=sys.stderr)
            return 1
        try:
            meta = yt.video_metadata(m["video_id"])
            dest = os.path.join(library_root, rel)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            print(f"  grabbing {label} ...")
            yt.download(m["video_id"], dest)
        except YtDlpError as exc:
            if not is_unavailable_error(exc):
                raise
            # Members-only / private / removed: skip this episode
            # and keep syncing the rest. Left unrecorded on purpose,
            # so a later sync retries it if it becomes public.
            print(f"  skip {label}: unavailable "
                  f"[{m['video_id']}] ({exc})")
            continue
        plot = clean_plot(meta.get("description"))
        nfo_path = dest[:-4] + ".nfo"
        with open(nfo_path, "w", encoding="utf-8") as fh:
            fh.write(episode_nfo(m["title"], m["season"], m["episode"],
                                 aired=meta.get("aired"), plot=plot))
        if not first_thumbnail:
            first_thumbnail = meta.get("thumbnail")
        Registry.record(series, m, "downloaded", file=rel,
                        aired=meta.get("aired"), plot=plot)
        registry.save()   # save per episode: a crash loses nothing
        grabbed += 1

    if not args.dry_run and library_root:
        series_dir = os.path.join(library_root, series["title"])
        os.makedirs(series_dir, exist_ok=True)
        aired = sorted(r["aired"] for r in series["episodes"].values()
                       if r.get("aired"))
        write_if_missing(os.path.join(series_dir, "tvshow.nfo"), tvshow_nfo(
            series["title"], plot=series.get("plot"),
            year=series.get("year") or (aired[0][:4] if aired else None),
            premiered=aired[0] if aired else None,
            genres=series.get("genres"),
            studio=series.get("channel_name")))
        if first_thumbnail:
            save_artwork(series_dir, first_thumbnail)
    return grabbed


def cmd_sync(args, config, registry):
    targets = registry.series
    if args.series:
        found = registry.find(args.series)
        if not found:
            print(f"No followed series matches {args.series!r}.",
                  file=sys.stderr)
            return 1
        targets = [found]
    if not targets:
        print("No series followed yet. `indiearr add <playlist-url>` first.")
        return 0
    total_grabbed = 0
    failures = 0
    for series in targets:
        try:
            result = _sync_series(args, config, registry, series)
        except YtDlpError as exc:
            # One broken playlist must not block every series after
            # it. Report it, keep going, fail the run at the end.
            print(f"{series['title']}: sync failed: {exc}",
                  file=sys.stderr)
            failures += 1
            continue
        if isinstance(result, int) and result < 0:
            return 1
        total_grabbed += result or 0
    if args.dry_run:
        print("Dry run: nothing downloaded, state unchanged.")
        return 1 if failures else 0
    registry.save()

    jellyfin = Jellyfin(config.get("jellyfin_url"),
                        config.get("jellyfin_api_key"))
    if jellyfin.configured and total_grabbed:
        try:
            print("Refreshing Jellyfin library ...")
            jellyfin.refresh_library()
            for series in targets:
                expected = sum(
                    1 for r in series["episodes"].values()
                    if r.get("state") == "downloaded")
                report = jellyfin.verify_series(series["title"], expected)
                if report.get("found"):
                    print(f"  {series['title']}: {report['episodes']}/"
                          f"{expected} episodes, "
                          f"LockData={report['lock_data']}, "
                          f"ProviderIds={report['provider_ids']}")
                    if report["unnumbered"]:
                        print(f"  WARNING unnumbered: {report['unnumbered']}")
                else:
                    print(f"  {series['title']}: not found in Jellyfin yet")
        except JellyfinError as exc:
            print(f"Jellyfin step failed: {exc}", file=sys.stderr)
            return 1
    elif total_grabbed:
        print("Jellyfin not configured; refresh your library manually.")
    return 1 if failures else 0


def cmd_adopt(args, config, registry):
    """Record episodes already in the library as downloaded, so the
    first sync grabs nothing already owned. Modifies no files."""
    library_root = config.get("library_root")
    if not library_root:
        print("library_root not configured; cannot adopt.",
              file=sys.stderr)
        return 1
    targets = registry.series
    if args.series:
        found = registry.find(args.series)
        if not found:
            print(f"No followed series matches {args.series!r}.",
                  file=sys.stderr)
            return 1
        targets = [found]
    if not targets:
        print("No series followed yet. `indiearr add <playlist-url>` first.")
        return 0
    yt = _ytdlp(config)
    for series in targets:
        listing = yt.playlist_entries(series["playlist_url"])
        entries = listing["entries"]
        pinned = series.get("channel_id")
        if pinned:
            entries = [e for e in entries
                       if not e.get("channel_id")
                       or e["channel_id"] == pinned]
        mapped = map_entries(entries, series, series.get("episodes"))
        on_disk = scan_library(os.path.join(library_root,
                                            series["title"]))
        adopt, already, missing, unmatched = match_adoption(
            mapped, on_disk, series.get("episodes"))
        print(f"{series['title']}: {len(adopt)} to adopt, "
              f"{len(already)} already tracked, "
              f"{len(missing)} mapped with no file, "
              f"{len(unmatched)} files unmatched")
        for item, rel in adopt:
            label = (f"S{item['season']:02d}E{item['episode']:02d} "
                     f"{item['title']}")
            print(f"  {'would adopt' if args.dry_run else 'adopting'} "
                  f"{label} <- {rel}")
            if not args.dry_run:
                Registry.record(series, item, "downloaded", file=rel)
        for item in missing:
            print(f"  missing S{item['season']:02d}"
                  f"E{item['episode']:02d} {item['title']} "
                  f"[{item['video_id']}]")
        for (season, episode), rel in sorted(unmatched.items()):
            print(f"  unmatched file S{season:02d}E{episode:02d}: {rel}")
        if not args.dry_run and adopt:
            registry.save()
    if args.dry_run:
        print("Dry run: state unchanged.")
    return 0


def cmd_list(args, config, registry):
    if not registry.series:
        print("No series followed yet.")
        return 0
    for s in registry.series:
        eps = s.get("episodes") or {}
        done = sum(1 for r in eps.values() if r.get("state") == "downloaded")
        print(f"{s['id']:<24} {s['title']}  "
              f"({done} episodes, channel {s.get('channel_name')})")
    return 0


def cmd_status(args, config, registry):
    print(f"Indiearr {__version__}")
    print(f"  config:       {config.get('_config_path') or '(defaults/env)'}")
    print(f"  state:        {config['state_path']}")
    print(f"  library_root: {config.get('library_root') or '(not set)'}")
    print(f"  yt-dlp:       {config['ytdlp_path']}")
    jf = Jellyfin(config.get("jellyfin_url"), config.get("jellyfin_api_key"))
    print(f"  jellyfin:     {config.get('jellyfin_url') or '(not set)'}"
          f"{' [key set]' if jf.configured else ''}")
    total = sum(len(s.get("episodes") or {}) for s in registry.series)
    print(f"  following:    {len(registry.series)} series, "
          f"{total} episodes tracked")
    return 0



def _fetcher(config):
    return PoliteFetcher(
        cache_dir=config.get("cache_dir"),
        cache_ttl=int(config.get("cache_ttl_hours") or 24) * 3600)


def cmd_harvest(args, config, registry):
    sources = [args.source] if args.source else None
    caps = dict(config.get("harvest_caps") or {})
    if args.cap is not None:
        for name in sources or SOURCES:
            caps[name] = args.cap
    fetcher = _fetcher(config)
    found, errors = harvest_sources(
        fetcher, sources=sources, caps=caps,
        progress=lambda msg: print(f"  {msg}"))
    for name, err in errors.items():
        print(f"  {name}: FAILED {err}", file=sys.stderr)
    store = CandidateStore(config["discovery_path"])
    # A partial harvest (one source) merges into the existing store
    # instead of wiping the other sources' candidates.
    if sources:
        kept = [c for c in store.candidates
                if not set(c.get("sources") or {}) <= set(sources)]
        found = kept + found
    merged = dedupe(found)
    ranked = rank(merged, thresholds=config.get("discovery_thresholds"),
                  include_junk=True)
    mark_followed(ranked, registry)
    store.replace(ranked)
    junk = sum(1 for c in ranked if c.get("junk_reason"))
    print(f"Harvested {len(found)} records -> {len(ranked)} candidates "
          f"({junk} filtered as junk). "
          f"Fetches: {fetcher.stats['fetched']} live, "
          f"{fetcher.stats['cached']} cached, "
          f"{fetcher.stats['robots_blocked']} robots-blocked.")
    print("Run `indiearr discover` to see the ranking.")
    return 1 if errors and not found else 0


def cmd_discover(args, config, registry):
    store = CandidateStore(config["discovery_path"])
    if not store.candidates:
        print("No candidates yet. Run `indiearr harvest` first.")
        return 0
    thresholds = dict(config.get("discovery_thresholds") or {})
    if args.min_episodes is not None:
        thresholds["min_episodes"] = args.min_episodes
    candidates = rank(list(store.candidates), thresholds=thresholds,
                      include_junk=args.include_junk)
    mark_followed(candidates, registry)
    if args.genre:
        from .discovery import normalize
        wanted = normalize(args.genre)
        candidates = [c for c in candidates
                      if wanted in {normalize(g)
                                    for g in c.get("genres") or []}]
    if args.source:
        candidates = [c for c in candidates
                      if args.source in (c.get("sources") or {})]
    candidates = candidates[:args.limit]
    if args.json:
        from .api import candidate_view
        print(json.dumps([candidate_view(c) for c in candidates],
                         indent=2, ensure_ascii=False))
        return 0
    for rank_no, cand in enumerate(candidates, 1):
        mark = " [following]" if cand.get("followed") else ""
        junk = f" [junk: {cand['junk_reason']}]" \
            if cand.get("junk_reason") else ""
        genres = "/".join((cand.get("genres") or [])[:2])
        print(f"{rank_no:>3}. {cand['score']:>5.1f}  {cand['title']} "
              f"— {cand.get('creator') or '?'} "
              f"({cand.get('episode_count') or '?'} eps"
              f"{', ' + genres if genres else ''}){mark}{junk}")
        print(f"     id: {cand['id']}  sources: "
              f"{', '.join(sorted(cand.get('sources') or {}))}")
        if args.why:
            for name, part in (cand.get("score_breakdown")
                               or {}).items():
                print(f"     {name:<18} {part['points']:>5.1f}/"
                      f"{part['max']:<3} {part['detail']}")
    return 0


def cmd_follow(args, config, registry):
    service = IndiearrService(config)
    try:
        view, created, summary = service.follow(args.candidate_id)
    except (KeyError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"{'Following' if created else 'Already following'}: "
          f"{view['title']} ({view['id']})")
    print(f"  follow URL: {summary['follow_url']}")
    print(f"  dry-run: {summary['playlist_entries']} playlist "
          f"entries, {summary['episodes_mapped']} episodes mapped, "
          f"{summary['skipped']} skipped")
    print("Run `indiearr sync --dry-run` to preview the grab, "
          "then `indiearr sync`.")
    return 0


def cmd_serve(args, config, registry):
    return serve(config, bind=args.bind, port=args.port)


def cmd_daemon(args, config, registry):
    from .firstrun import daemon
    return daemon(args.config, bind=args.bind, port=args.port)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="indiearr",
        description="Indie series the databases missed, in your library.")
    parser.add_argument("--config", help="path to config.json")
    parser.add_argument("--version", action="version",
                        version=f"indiearr {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("add", help="follow a series playlist")
    p.add_argument("playlist_url")
    p.add_argument("--title", help="series title (default: playlist title)")
    p.add_argument("--alias", action="append",
                   help="alternate series name in video titles (repeatable)")
    p.add_argument("--default-season", type=int, default=1)
    p.add_argument("--season-map", action="append", metavar="REGEX=SEASON",
                   help="title regex -> season (repeatable), "
                        "e.g. 'prologue=0'")
    p.add_argument("--ignore-pattern", action="append",
                   help="title regex to skip, e.g. spin-offs (repeatable)")
    p.add_argument("--ignore-video", action="append",
                   help="video ID to skip (repeatable)")
    p.add_argument("--reverse", action="store_true",
                   help="playlist is newest-first; reverse it for "
                        "release-order numbering")
    p.add_argument("--genre", action="append")
    p.add_argument("--plot")
    p.add_argument("--year", type=int)
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("sync", help="grab new episodes")
    p.add_argument("--series", help="only this series (slug or title)")
    p.add_argument("--dry-run", action="store_true",
                   help="show what would be grabbed; download nothing")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("adopt",
                       help="record episodes already in the library "
                            "as downloaded (no files modified)")
    p.add_argument("--series", help="only this series (slug or title)")
    p.add_argument("--dry-run", action="store_true",
                   help="show what would be adopted; change nothing")
    p.set_defaults(func=cmd_adopt)

    p = sub.add_parser("list", help="list followed series")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("status", help="config and registry summary")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("harvest",
                       help="refresh discovery candidates from indexes")
    p.add_argument("--source", choices=sorted(SOURCES),
                   help="only this index (default: all)")
    p.add_argument("--cap", type=int,
                   help="detail-page cap per source")
    p.set_defaults(func=cmd_harvest)

    p = sub.add_parser("discover",
                       help="ranked discovery candidates")
    p.add_argument("--source", choices=sorted(SOURCES))
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--genre")
    p.add_argument("--min-episodes", type=int)
    p.add_argument("--include-junk", action="store_true",
                   help="show filtered candidates too, with reasons")
    p.add_argument("--why", action="store_true",
                   help="show the score breakdown per candidate")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("follow",
                       help="follow a discovery candidate by id")
    p.add_argument("candidate_id")
    p.set_defaults(func=cmd_follow)

    p = sub.add_parser("serve", help="HTTP API for front ends")
    p.add_argument("--bind", help="default: config api_bind")
    p.add_argument("--port", type=int, help="default: config api_port")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("daemon",
                       help="API + /setup page + scheduled sync and "
                            "harvest (the Docker image runs this)")
    p.add_argument("--bind", help="default: config api_bind")
    p.add_argument("--port", type=int, help="default: config api_port")
    p.set_defaults(func=cmd_daemon)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    config = load_config(args.config)
    registry = Registry(config["state_path"])
    try:
        return args.func(args, config, registry)
    except YtDlpError as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Polite HTTP fetching for index harvesting.

Rules, always: identifiable User-Agent, robots.txt respected
(urllib.robotparser, cached per host), a minimum interval between
requests to the same host, and a disk cache with TTL so re-runs and
ranking iterations don't re-hammer small index sites. These indexes
are tiny operations run by enthusiasts; Indiearr must be a good
citizen or it becomes the reason they block scrapers.
"""

import hashlib
import json
import os
import time
import urllib.parse
import urllib.request
import urllib.robotparser

USER_AGENT = "Indiearr/0.2 (+https://github.com/robybrisson/indiearr)"


class FetchError(RuntimeError):
    pass


class RobotsDisallowed(FetchError):
    pass


class PoliteFetcher:
    def __init__(self, cache_dir=None, min_interval=1.0,
                 cache_ttl=24 * 3600, user_agent=USER_AGENT,
                 timeout=30, respect_robots=True):
        self.cache_dir = cache_dir
        self.min_interval = min_interval
        self.cache_ttl = cache_ttl
        self.user_agent = user_agent
        self.timeout = timeout
        self.respect_robots = respect_robots
        self._last_request = {}     # host -> monotonic time
        self._robots = {}           # host -> RobotFileParser | None
        self.stats = {"fetched": 0, "cached": 0, "robots_blocked": 0}
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)

    # -- cache ------------------------------------------------------
    def _cache_path(self, url):
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return os.path.join(self.cache_dir, digest + ".json")

    def _cache_read(self, url, ttl):
        if not self.cache_dir:
            return None
        path = self._cache_path(url)
        try:
            with open(path, encoding="utf-8") as fh:
                entry = json.load(fh)
        except (OSError, ValueError):
            return None
        if entry.get("url") != url:
            return None
        if time.time() - entry.get("fetched_at", 0) > ttl:
            return None
        return entry.get("body")

    def _cache_write(self, url, body):
        if not self.cache_dir:
            return
        path = self._cache_path(url)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"url": url, "fetched_at": time.time(),
                       "body": body}, fh)
        os.replace(tmp, path)

    # -- robots -----------------------------------------------------
    def _robots_for(self, scheme, host):
        if host in self._robots:
            return self._robots[host]
        parser = urllib.robotparser.RobotFileParser()
        robots_url = f"{scheme}://{host}/robots.txt"
        try:
            body = self._raw_get(robots_url)
            parser.parse(body.splitlines())
        except FetchError:
            # No robots.txt (or unreachable): standard practice is
            # "everything allowed". Record as None = allow all.
            parser = None
        self._robots[host] = parser
        return parser

    def allowed(self, url):
        if not self.respect_robots:
            return True
        parts = urllib.parse.urlparse(url)
        parser = self._robots_for(parts.scheme, parts.netloc)
        if parser is None:
            return True
        return parser.can_fetch(self.user_agent, url)

    # -- fetching ---------------------------------------------------
    def _throttle(self, host):
        last = self._last_request.get(host)
        if last is not None:
            wait = self.min_interval - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
        self._last_request[host] = time.monotonic()

    def _raw_get(self, url):
        parts = urllib.parse.urlparse(url)
        self._throttle(parts.netloc)
        request = urllib.request.Request(
            url, headers={"User-Agent": self.user_agent,
                          "Accept": "text/html,application/xhtml+xml,"
                                    "application/xml;q=0.9,*/*;q=0.5"})
        try:
            with urllib.request.urlopen(request,
                                        timeout=self.timeout) as resp:
                raw = resp.read()
                charset = resp.headers.get_content_charset() or "utf-8"
        except Exception as exc:  # HTTPError, URLError, timeout...
            raise FetchError(f"GET {url} failed: {exc}") from exc
        return raw.decode(charset, errors="replace")

    def get(self, url, ttl=None, force=False):
        """Fetch url as text. Cached within TTL unless force=True.
        Raises RobotsDisallowed if robots.txt forbids the path."""
        ttl = self.cache_ttl if ttl is None else ttl
        if not force:
            body = self._cache_read(url, ttl)
            if body is not None:
                self.stats["cached"] += 1
                return body
        if not self.allowed(url):
            self.stats["robots_blocked"] += 1
            raise RobotsDisallowed(
                f"robots.txt disallows {url} for {self.user_agent}")
        body = self._raw_get(url)
        self.stats["fetched"] += 1
        self._cache_write(url, body)
        return body

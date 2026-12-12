"""Minimal Jellyfin client: library refresh + verify.

API key comes from config/env only, never hardcoded, never logged.
"""

import json
import time
import urllib.parse
import urllib.request


class JellyfinError(RuntimeError):
    pass


class Jellyfin:
    def __init__(self, base_url, api_key):
        self.base = (base_url or "").rstrip("/")
        self.api_key = api_key

    @property
    def configured(self):
        return bool(self.base and self.api_key)

    def _request(self, method, path, params=None):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, method=method, headers={
            "X-Emby-Token": self.api_key,
            "Accept": "application/json",
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read()
        except Exception as exc:
            raise JellyfinError(f"Jellyfin {method} {path} failed: {exc}")
        return json.loads(body) if body else None

    def refresh_library(self):
        self._request("POST", "/Library/Refresh")

    def find_series(self, title):
        data = self._request("GET", "/Items", {
            "Recursive": "true",
            "IncludeItemTypes": "Series",
            "SearchTerm": title,
            "Fields": "ProviderIds,Path",
        })
        for item in (data or {}).get("Items", []):
            if item.get("Name", "").lower() == title.lower():
                return item
        return None

    def episodes(self, series_id):
        data = self._request("GET", "/Items", {
            "ParentId": series_id,
            "Recursive": "true",
            "IncludeItemTypes": "Episode",
            "Fields": "ProviderIds,Path",
        })
        return (data or {}).get("Items", [])

    def verify_series(self, title, expected_episodes, wait_s=60,
                      poll_s=5):
        """After a refresh, confirm the series landed with the right
        episode count, LockData on, and no provider IDs (a provider
        ID means Jellyfin re-identified it against TMDB — the
        Knights of Sidonia failure mode)."""
        deadline = time.time() + wait_s
        last = None
        while True:
            item = self.find_series(title)
            if item:
                eps = self.episodes(item["Id"])
                last = {
                    "found": True,
                    "series_id": item["Id"],
                    "lock_data": item.get("LockData"),
                    "provider_ids": item.get("ProviderIds") or {},
                    "episodes": len(eps),
                    "expected": expected_episodes,
                    "unnumbered": [
                        e.get("Name") for e in eps
                        if e.get("ParentIndexNumber") is None
                        or e.get("IndexNumber") is None],
                }
                if len(eps) >= expected_episodes and not last["unnumbered"]:
                    return last
            if time.time() >= deadline:
                return last or {"found": False, "expected": expected_episodes}
            time.sleep(poll_s)

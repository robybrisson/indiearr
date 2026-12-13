"""Configuration loading.

Resolution order: --config flag / INDIEARR_CONFIG env, ./config.json,
~/.config/indiearr/config.json, then defaults. Environment variables
INDIEARR_LIBRARY_ROOT, INDIEARR_YTDLP, INDIEARR_JELLYFIN_URL and
INDIEARR_JELLYFIN_API_KEY override file values. No secrets are ever
hardcoded; the Jellyfin API key comes from config or env only.
"""

import json
import os

# Audio preference matters: YouTube auto-dubs add per-language audio
# formats (e.g. 140-0 de-DE, 140-1 pt-BR, 140-2 en-US original) whose
# bitrates can edge out the original by a hair, so a plain `ba` picks
# a dub. Prefer the format YouTube marks "original (default)" in
# format_note first (correct for non-English originals too), then any
# English track, then best available.
_AUDIO_PREFS = (
    "[format_note*=original][ext=m4a]",
    "[language^=en][ext=m4a]",
    "[ext=m4a]",
    "[format_note*=original]",
    "[language^=en]",
    "",
)
_VIDEO = "bv*[height<=1080][vcodec^=avc]"
DEFAULT_FORMAT = "/".join(
    [f"{_VIDEO}+ba{pref}" for pref in _AUDIO_PREFS]
    + [
        "b[height<=1080][ext=mp4][format_note*=original]",
        "b[height<=1080][ext=mp4][language^=en]",
        "b[height<=1080][ext=mp4]",
        "b[height<=1080]",
        "b",
    ]
)

DEFAULTS = {
    "library_root": None,          # required for sync downloads
    "ytdlp_path": "yt-dlp",
    "format": DEFAULT_FORMAT,
    "jellyfin_url": None,          # e.g. http://192.168.1.100:8096
    "jellyfin_api_key": None,
    "state_path": None,            # default: alongside config / cwd
    "discovery_path": None,        # default: alongside state file
    "cache_dir": None,             # harvest cache; default alongside state
    "cache_ttl_hours": 24,
    "harvest_caps": None,          # {source: detail-page cap}
    "discovery_thresholds": None,  # {min_episodes, min_runtime_minutes}
    "api_bind": "0.0.0.0",         # LAN-friendly; set 127.0.0.1 to lock down
    "api_port": 8904,
    "api_token": None,             # optional; required in X-Indiearr-Token
    # `indiearr daemon` (the Docker image) runs these on a schedule;
    # 0 turns one off. Cron/systemd-timer installs can ignore them.
    "sync_interval_hours": 6,
    "harvest_interval_hours": 24,
}

ENV_OVERRIDES = {
    "INDIEARR_LIBRARY_ROOT": "library_root",
    "INDIEARR_YTDLP": "ytdlp_path",
    "INDIEARR_JELLYFIN_URL": "jellyfin_url",
    "INDIEARR_JELLYFIN_API_KEY": "jellyfin_api_key",
    "INDIEARR_STATE": "state_path",
    "INDIEARR_API_TOKEN": "api_token",
}


def find_config(explicit=None):
    candidates = []
    if explicit:
        candidates.append(explicit)
    if os.environ.get("INDIEARR_CONFIG"):
        candidates.append(os.environ["INDIEARR_CONFIG"])
    candidates.append(os.path.join(os.getcwd(), "config.json"))
    candidates.append(os.path.expanduser("~/.config/indiearr/config.json"))
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def load_config(explicit=None):
    config = dict(DEFAULTS)
    path = find_config(explicit)
    if path:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        for key in DEFAULTS:
            if key in data:
                config[key] = data[key]
        config["_config_path"] = path
    for env, key in ENV_OVERRIDES.items():
        if os.environ.get(env):
            config[key] = os.environ[env]
    if not config["state_path"]:
        base = os.path.dirname(os.path.abspath(path)) if path else os.getcwd()
        config["state_path"] = os.path.join(base, "indiearr-state.json")
    state_dir = os.path.dirname(os.path.abspath(config["state_path"]))
    if not config["discovery_path"]:
        config["discovery_path"] = os.path.join(
            state_dir, "indiearr-discovery.json")
    if not config["cache_dir"]:
        config["cache_dir"] = os.path.join(state_dir, ".indiearr-cache")
    return config

"""First-run web setup and the all-in-one daemon.

``python -m indiearr daemon`` (the Docker image's command) serves the
HTTP API, syncs followed series every ``sync_interval_hours`` and
refreshes discovery every ``harvest_interval_hours``. Until a config
exists it serves only a setup page at ``/setup`` that asks for the
library folder and Jellyfin, tests them, writes config.json and
restarts.

Once configured, the setup API needs a Jellyfin administrator's
sign-in (or the api_token), so a random device on the LAN cannot
repoint Indiearr. Secrets never go back to the browser.

Stdlib only.
"""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config as config_mod

TIMEOUT = 8
CLIENT_AUTH = ('MediaBrowser Client="Indiearr setup", Device="server", '
               'DeviceId="indiearr-setup", Version="1"')

PLAIN_KEYS = ("library_root", "jellyfin_url", "ytdlp_path",
              "sync_interval_hours", "harvest_interval_hours")
SECRET_KEYS = ("jellyfin_api_key", "api_token")
CONTAINER_DEFAULTS = {"library_root": "/data/media/youtube"}

_STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
_pending = {}
_pending_lock = threading.Lock()


class SetupError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def is_configured(explicit=None):
    if config_mod.find_config(explicit):
        return True
    return bool(os.environ.get("INDIEARR_LIBRARY_ROOT"))


def in_container():
    return (os.path.exists("/.dockerenv")
            or os.environ.get("INDIEARR_IN_CONTAINER") == "1")


def config_target(explicit=None):
    found = config_mod.find_config(explicit)
    if found:
        return found
    return (explicit or os.environ.get("INDIEARR_CONFIG")
            or os.path.join(os.getcwd(), "config.json"))


def _request(url, headers=None, data=None, method=None):
    req = urllib.request.Request(url, data=data, method=method,
                                 headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.read(1_000_000).decode(errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (urllib.error.URLError, OSError, ValueError):
        return 0, ""


def _json(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def _base(url):
    url = (url or "").strip().rstrip("/")
    if url and "://" not in url:
        url = "http://" + url
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise SetupError("enter a URL like http://jellyfin:8096")
    return url


def _token_header(token):
    return {"Authorization": f'{CLIENT_AUTH}, Token="{token}"'}


def jellyfin_sign_in(base, username, password):
    """(token, user) for a Jellyfin login, or None if rejected."""
    status, body = _request(
        base + "/Users/AuthenticateByName",
        headers={"Authorization": CLIENT_AUTH,
                 "Content-Type": "application/json"},
        data=json.dumps({"Username": username, "Pw": password or ""}).encode(),
        method="POST")
    if status == 0:
        raise SetupError(f"could not reach Jellyfin at {base}", status=503)
    data = _json(body) if status == 200 else None
    if not data or not data.get("AccessToken"):
        return None
    return data["AccessToken"], data.get("User") or {}


def jellyfin_user(base, token):
    if not token or any(ch in token for ch in '",\r\n'):
        return None
    status, body = _request(base + "/Users/Me", headers=_token_header(token))
    return _json(body) if status == 200 else None


def _is_admin(user):
    return bool(user and (user.get("Policy") or {}).get("IsAdministrator"))


def _create_key(base, username, password):
    signed = jellyfin_sign_in(base, username, password)
    if not signed:
        raise SetupError("wrong Jellyfin username or password")
    token, user = signed
    if not _is_admin(user):
        raise SetupError("that Jellyfin user is not an administrator")
    status, _ = _request(base + "/Auth/Keys?App=Indiearr",
                         headers=_token_header(token), data=b"",
                         method="POST")
    if status not in (200, 204):
        raise SetupError(f"Jellyfin would not create an API key "
                         f"(HTTP {status})")
    _, body = _request(base + "/Auth/Keys", headers=_token_header(token))
    keys = [k for k in (_json(body) or {}).get("Items") or []
            if k.get("AppName") == "Indiearr"]
    if not keys:
        raise SetupError("Jellyfin created the key but did not list it")
    keys.sort(key=lambda k: k.get("DateCreated") or "")
    return keys[-1]["AccessToken"]


def _current(cfg, key):
    with _pending_lock:
        if _pending.get(key):
            return _pending[key]
    return cfg.get(key)


def state(cfg):
    values = {key: cfg.get(key) for key in PLAIN_KEYS}
    if not is_configured() and in_container():
        for key, value in CONTAINER_DEFAULTS.items():
            values[key] = values.get(key) or value
    return {"configured": is_configured(), "in_container": in_container(),
            "config_path": config_target(), "values": values,
            "secrets_set": {k: bool(_current(cfg, k)) for k in SECRET_KEYS}}


def test(service, fields, cfg):
    fields = {k: ("" if v is None else str(v)) for k, v in
              (fields or {}).items()}
    if service == "jellyfin":
        base = _base(fields.get("jellyfin_url"))
        key = fields.get("jellyfin_api_key", "").strip()
        created = False
        user = fields.get("jellyfin_admin_user", "").strip()
        if not key and user:
            key = _create_key(base, user,
                              fields.get("jellyfin_admin_password", ""))
            with _pending_lock:
                _pending["jellyfin_api_key"] = key
            created = True
        key = key or _current(cfg, "jellyfin_api_key")
        if not key:
            raise SetupError("enter a Jellyfin API key, or an "
                             "administrator's username and password")
        status, body = _request(base + "/System/Info",
                                headers={"X-Emby-Token": key})
        if status == 0:
            raise SetupError(f"could not reach Jellyfin at {base}")
        if status in (401, 403):
            raise SetupError("Jellyfin rejected the API key")
        info = _json(body)
        if status != 200 or not isinstance(info, dict):
            raise SetupError(f"{base} did not answer like Jellyfin "
                             f"(HTTP {status})")
        result = {"ok": True, "version": info.get("Version"),
                  "key_created": created}
        _, body = _request(base + "/Library/VirtualFolders",
                           headers={"X-Emby-Token": key})
        root = fields.get("library_root", "").rstrip("/")
        paths = [p.rstrip("/") for f in (_json(body) or [])
                 for p in (f.get("Locations") or [])]
        if root and paths and root not in paths:
            result["warning"] = (f"no Jellyfin library uses {root} yet; add "
                                 "a Shows library on that folder (as "
                                 "Jellyfin sees it)")
        return result
    if service == "library":
        root = fields.get("library_root", "").strip()
        if not root:
            raise SetupError("enter the folder Indiearr downloads into")
        parent = root if os.path.isdir(root) else os.path.dirname(root)
        if not os.path.isdir(parent):
            raise SetupError(f"{root} does not exist here (is /data "
                             "mounted?)")
        if not os.access(parent, os.W_OK):
            raise SetupError(f"Indiearr cannot write to {parent}")
        return {"ok": True}
    if service == "tools":
        ytdlp = fields.get("ytdlp_path", "").strip() or "yt-dlp"
        try:
            out = subprocess.run([ytdlp, "--version"], capture_output=True,
                                 text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            raise SetupError(f"yt-dlp not found ({ytdlp})")
        result = {"ok": True, "version": out.stdout.strip()}
        missing = [t for t in ("ffmpeg", "deno") if not shutil.which(t)]
        if missing:
            result["warning"] = (f"{' and '.join(missing)} not found; "
                                 "yt-dlp needs ffmpeg to merge video and "
                                 "audio, and a JavaScript runtime (deno) "
                                 "for YouTube")
        return result
    raise SetupError(f"unknown service {service!r}", status=404)


def build_config(fields, existing):
    data = dict(existing)
    for key in PLAIN_KEYS:
        value = fields.get(key)
        if isinstance(value, str):
            value = value.strip()
        if value in (None, ""):
            continue
        if key.endswith("_hours"):
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise SetupError(f"{key} must be a number")
        if key == "jellyfin_url":
            value = _base(value)
        data[key] = value
    for key in SECRET_KEYS:
        value = (fields.get(key) or "").strip()
        if not value:
            with _pending_lock:
                value = _pending.get(key)
        if value:
            data[key] = value
    if in_container():
        for key, value in CONTAINER_DEFAULTS.items():
            data.setdefault(key, value)
    if not data.get("library_root"):
        raise SetupError("the library folder is required")
    data["setup_complete"] = True
    return data


def save(fields, path=None):
    path = path or config_target()
    existing = {}
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as fh:
                existing = json.load(fh)
        except (OSError, ValueError) as exc:
            raise SetupError(f"cannot read {path}: {exc}", status=500)
    data = build_config(fields or {}, existing)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)
    with _pending_lock:
        _pending.clear()
    return path


def restart(delay=0.7):
    """Re-exec the daemon so it starts with the new config."""
    def go():
        time.sleep(delay)
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable, "-m", "indiearr"]
                 + sys.argv[1:])
    threading.Thread(target=go, daemon=True).start()


# -- HTTP glue (called from api.make_handler's Handler) ----------------------


def _admin_ok(handler, cfg):
    if not is_configured():
        return True
    token = cfg.get("api_token")
    if token and handler.headers.get("X-Indiearr-Token") == token:
        return True
    base = cfg.get("jellyfin_url")
    if base:
        user = jellyfin_user(base.rstrip("/"),
                             (handler.headers.get("X-Emby-Token") or "")
                             .strip())
        return _is_admin(user)
    return not token  # nothing to check against: API is open anyway


def handle(handler, method, path, cfg, setup_mode):
    """Serve setup routes (and setup-mode guards). True if handled."""
    if path == "/setup" and method == "GET":
        with open(os.path.join(_STATIC, "setup.html"), encoding="utf-8") as fh:
            body = fh.read().encode()
        handler.send_response(200)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
        return True
    if path.startswith("/api/setup/"):
        try:
            length = int(handler.headers.get("Content-Length") or 0)
            body = {}
            if length:
                try:
                    body = json.loads(handler.rfile.read(length) or b"{}")
                except ValueError:
                    raise SetupError("invalid JSON")
            if path == "/api/setup/login" and method == "POST":
                base = cfg.get("jellyfin_url")
                if not base:
                    raise SetupError("Jellyfin is not configured", 404)
                signed = jellyfin_sign_in(base.rstrip("/"),
                                          str(body.get("username") or ""),
                                          str(body.get("password") or ""))
                if not signed:
                    raise SetupError("wrong Jellyfin username or password",
                                     401)
                if not _is_admin(signed[1]):
                    raise SetupError("that account is not a Jellyfin "
                                     "administrator", 403)
                return handler._send(200, {"token": signed[0]}) or True
            admin = _admin_ok(handler, cfg)
            if path == "/api/setup/state" and method == "GET":
                if not admin:
                    return handler._send(200, {
                        "configured": True,
                        "sign_in_required": True}) or True
                payload = state(cfg)
                payload["sign_in_required"] = False
                return handler._send(200, payload) or True
            if not admin:
                raise SetupError("sign in as a Jellyfin administrator to "
                                 "change Indiearr's setup", 401)
            if path == "/api/setup/test" and method == "POST":
                return handler._send(200, test(body.get("service"),
                                               body.get("fields"), cfg)) \
                    or True
            if path == "/api/setup/save" and method == "POST":
                saved = save(body.get("fields") or {})
                handler._send(200, {"saved": True, "path": saved,
                                    "restarting": True})
                restart()
                return True
            raise SetupError("not found", 404)
        except SetupError as exc:
            handler._send(exc.status, {"error": str(exc)})
            return True
    if not setup_mode:
        return False
    if method == "GET" and path == "/":
        handler.send_response(302)
        handler.send_header("Location", "/setup")
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return True
    if path == "/api/health":
        handler._send(200, {"ok": True, "setup_required": True})
        return True
    handler._send(503, {"error": "Indiearr is not set up yet: open /setup "
                                 "in a browser"})
    return True


# -- daemon --------------------------------------------------------------------


def _drop_privileges(config_dir):
    """As root with PUID set (containers): own /config, then become PUID."""
    if os.name != "posix" or os.geteuid() != 0 or "PUID" not in os.environ:
        return
    uid = int(os.environ["PUID"])
    gid = int(os.environ.get("PGID", uid))
    os.makedirs(config_dir, exist_ok=True)
    for root, _dirs, files in os.walk(config_dir):
        for name in [root] + [os.path.join(root, f) for f in files]:
            try:
                os.chown(name, uid, gid)
            except OSError:
                pass
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    os.environ["HOME"] = config_dir


def _every(hours, job, name, initial_delay=60):
    def loop():
        time.sleep(initial_delay)
        while True:
            try:
                print(f"{name}: starting", flush=True)
                job()
            except Exception as exc:  # keep the schedule alive
                print(f"{name}: failed: {exc}", flush=True)
            time.sleep(max(hours, 0.25) * 3600)
    threading.Thread(target=loop, name=name, daemon=True).start()


def daemon(explicit=None, bind=None, port=None):
    """API + setup + scheduled sync/harvest in one process."""
    umask = os.environ.get("UMASK")
    if umask:
        os.umask(int(umask, 8))
    target = config_target(explicit)
    _drop_privileges(os.path.dirname(os.path.abspath(target)))
    from argparse import Namespace
    from . import api, cli
    from .registry import Registry
    setup_mode = not is_configured(explicit)
    cfg = config_mod.load_config(explicit)
    if setup_mode:
        print("Indiearr is not set up yet: open http://<this-server>:"
              f"{port or cfg.get('api_port') or 8904}/setup", flush=True)
    else:
        sync_hours = float(cfg.get("sync_interval_hours") or 0)
        if sync_hours > 0:
            _every(sync_hours, lambda: cli.cmd_sync(
                Namespace(series=None, dry_run=False), cfg,
                Registry(cfg["state_path"])), "sync")
        harvest_hours = float(cfg.get("harvest_interval_hours") or 0)
        if harvest_hours > 0:
            _every(harvest_hours, lambda: cli.cmd_harvest(
                Namespace(source=None, cap=None), cfg,
                Registry(cfg["state_path"])), "harvest", initial_delay=300)
    return api.serve(cfg, bind=bind, port=port, setup_mode=setup_mode)

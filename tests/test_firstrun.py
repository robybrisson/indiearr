"""Tests: first-run setup page and its gating."""

import http.client
import json
import os
import stat
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from indiearr import firstrun
from indiearr.api import IndiearrService, make_handler

KEY = "good-key"
ADMIN, VIEWER = "admin-token", "viewer-token"


class FakeJellyfin(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status, payload=None):
        body = json.dumps(payload).encode() if payload is not None else b""
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        auth = self.headers.get("Authorization") or ""
        if self.path == "/System/Info":
            if self.headers.get("X-Emby-Token") == KEY:
                return self._send(200, {"Version": "10.10"})
            return self._send(401)
        if self.path == "/Library/VirtualFolders":
            return self._send(200, [{"Locations": ["/data/media/youtube"]}])
        if self.path == "/Users/Me":
            if f'Token="{ADMIN}"' in auth:
                return self._send(200, {"Policy": {"IsAdministrator": True}})
            if f'Token="{VIEWER}"' in auth:
                return self._send(200, {"Policy": {"IsAdministrator": False}})
            return self._send(401)
        self._send(404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/Users/AuthenticateByName":
            if body == {"Username": "admin", "Pw": "pw"}:
                return self._send(200, {"AccessToken": ADMIN, "User": {
                    "Policy": {"IsAdministrator": True}}})
            return self._send(401)
        self._send(404)


class SetupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.jf = ThreadingHTTPServer(("127.0.0.1", 0), FakeJellyfin)
        cls.jf_url = f"http://127.0.0.1:{cls.jf.server_address[1]}"
        threading.Thread(target=cls.jf.serve_forever, daemon=True).start()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cfg = {"jellyfin_url": cls.jf_url, "api_token": None,
                   "state_path": os.path.join(cls.tmp.name, "s.json"),
                   "discovery_path": os.path.join(cls.tmp.name, "d.json"),
                   "ytdlp_path": "yt-dlp"}
        cls.servers = {}
        for mode in (True, False):
            srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(
                IndiearrService(cls.cfg), setup_mode=mode))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            cls.servers[mode] = srv

    @classmethod
    def tearDownClass(cls):
        for srv in list(cls.servers.values()) + [cls.jf]:
            srv.shutdown()
            srv.server_close()
        cls.tmp.cleanup()

    def _call(self, setup_mode, method, path, body=None, headers=None):
        port = self.servers[setup_mode].server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request(method, path,
                     body=json.dumps(body).encode() if body else None,
                     headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), data

    def test_setup_mode_redirects_and_blocks(self):
        status, headers, _ = self._call(True, "GET", "/")
        self.assertEqual((status, headers["Location"]), (302, "/setup"))
        status, _, _ = self._call(True, "GET", "/api/series")
        self.assertEqual(status, 503)
        status, _, body = self._call(True, "GET", "/api/health")
        self.assertTrue(json.loads(body)["setup_required"])
        status, _, body = self._call(True, "GET", "/setup")
        self.assertIn(b"Indiearr setup", body)

    def test_normal_mode_untouched(self):
        status, _, body = self._call(False, "GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertNotIn("setup_required", json.loads(body))

    def test_jellyfin_test(self):
        result = firstrun.test("jellyfin", {
            "jellyfin_url": self.jf_url, "jellyfin_api_key": KEY,
            "library_root": "/data/media/other"}, {})
        self.assertEqual(result["version"], "10.10")
        self.assertIn("no Jellyfin library", result["warning"])
        with self.assertRaisesRegex(firstrun.SetupError, "rejected"):
            firstrun.test("jellyfin", {"jellyfin_url": self.jf_url,
                                       "jellyfin_api_key": "bad"}, {})

    def test_configured_needs_admin(self):
        req = {"service": "library", "fields": {"library_root":
                                                self.tmp.name}}
        with patch.object(firstrun, "is_configured", return_value=True):
            status, _, body = self._call(False, "GET", "/api/setup/state")
            self.assertTrue(json.loads(body)["sign_in_required"])
            status, _, _ = self._call(False, "POST", "/api/setup/test", req,
                                      {"X-Emby-Token": VIEWER})
            self.assertEqual(status, 401)
            status, _, body = self._call(False, "POST", "/api/setup/login",
                                         {"username": "admin",
                                          "password": "pw"})
            token = json.loads(body)["token"]
            status, _, body = self._call(False, "POST", "/api/setup/test",
                                         req, {"X-Emby-Token": token})
            self.assertEqual(status, 200, body)

    def test_save_merges(self):
        path = os.path.join(self.tmp.name, "conf", "config.json")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as fh:
            json.dump({"harvest_caps": {"glu": 5}, "jellyfin_api_key": "old"},
                      fh)
        firstrun.save({"library_root": "/data/media/youtube",
                       "jellyfin_api_key": "", "sync_interval_hours": "3"},
                      path=path)
        with open(path) as fh:
            data = json.load(fh)
        self.assertEqual(data["harvest_caps"], {"glu": 5})
        self.assertEqual(data["jellyfin_api_key"], "old")
        self.assertEqual(data["sync_interval_hours"], 3.0)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_library_required(self):
        with self.assertRaises(firstrun.SetupError):
            firstrun.build_config({}, {})

    def test_state_hides_secrets(self):
        st = firstrun.state({"jellyfin_api_key": "very-secret"})
        self.assertNotIn("very-secret", json.dumps(st))
        self.assertTrue(st["secrets_set"]["jellyfin_api_key"])


if __name__ == "__main__":
    unittest.main()

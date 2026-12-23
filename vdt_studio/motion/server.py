"""A tiny local web server for the tool-motion page.

The replay page is a normal web page that loads its data files with fetch().  Serving it from 127.0.0.1 (this
computer only, read only, no internet) works the same inside the Studio window and in an ordinary web browser.
Two folders are served: the page itself (resources/motion) and, under /data/, the built data of the open run.
"""
from __future__ import annotations

import logging
import os
import posixpath
import threading
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("vdt.motion")
PAGE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "resources", "motion")


class _Handler(SimpleHTTPRequestHandler):
    server_version = "VDTMotion/1"
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".json": "application/json", ".html": "text/html; charset=utf-8"}

    def log_message(self, fmt, *args):          # keep the console and the log quiet
        pass

    def _allowed(self):
        host = (self.headers.get("Host") or "").lower()
        return host in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")

    def do_GET(self):
        if self._allowed():
            super().do_GET()
        else:
            self.send_error(403)

    def do_HEAD(self):
        if self._allowed():
            super().do_HEAD()
        else:
            self.send_error(403)

    def list_directory(self, path):               # never list folders
        self.send_error(404)
        return None

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def translate_path(self, path):
        path = posixpath.normpath(urllib.parse.unquote(urllib.parse.urlsplit(path).path))
        parts = [p for p in path.split("/") if p and p not in (".", "..")]
        base = PAGE_DIR
        if parts and parts[0] == "data":
            base, parts = self.server.data_dir, parts[1:]
        if not base:
            return os.path.join(PAGE_DIR, "__none__")
        target = os.path.abspath(os.path.join(base, *parts)) if parts else os.path.join(base, "index.html")
        if os.path.commonpath([os.path.abspath(base), target]) != os.path.abspath(base):
            return os.path.join(PAGE_DIR, "__none__")
        return target


class MotionServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.data_dir = None

    @property
    def port(self) -> int:
        return self.server_port

    def url(self, theme=None, extra=""):
        q = [f"{k}={v}" for k, v in (("theme", theme),) if v]
        if extra:
            q.append(extra)
        return f"http://127.0.0.1:{self.port}/index.html" + ("?" + "&".join(q) if q else "")


_server = None
_lock = threading.Lock()


def get_server() -> MotionServer:
    """The one server of this program (started the first time it is asked for)."""
    global _server
    with _lock:
        if _server is None:
            _server = MotionServer()
            threading.Thread(target=_server.serve_forever, name="vdt-motion-server", daemon=True).start()
            log.info("motion page server on 127.0.0.1:%d", _server.port)
        return _server

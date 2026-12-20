"""The bridge's HTTP API, and the timer that runs photo-screensaver's background check.

  GET  /health                                   no token; counts only, no photo data
  GET  /frame?dir=next|prev|current&panel=b1|84  161 280 bytes: black plane, red plane (see frame.py)
  POST /report?id=<asset>&panel=b1|84            tags Screensaver/Badge, blocks it, answers like dir=next
  GET  /preview.png?id=<asset>&panel=b1|84       the dithered frame as a PNG (id defaults to the current photo)

Everything but /health needs `Authorization: Bearer <token>` (the token is in the config file). An optional
`badge=<name>` keeps a separate history per badge; it defaults to "badge".
"""
import hmac, json, re, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import env, frame
from .env import core
from .photos import ImmichError, NothingToShow, Photos

BRIDGE_DIR = Path(__file__).resolve().parent.parent


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, file=sys.stderr, flush=True)


def utc_offset_s(t=None):
    """This Mac's offset from UTC now, in seconds east (the badge's clock runs in UTC)."""
    return time.localtime(t).tm_gmtoff


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t)) if t else None


class Checker(threading.Thread):
    """Runs `python -m badge_bridge check` (screen.run) a while after the last run finished, like the PC's
    systemd timer (OnUnitInactiveSec=10min). Waits quietly until the Immich key and address are set."""

    def __init__(self, app, first_delay=60):
        super().__init__(daemon=True, name="checker")
        self.app, self.first_delay = app, first_delay
        self.running, self.wake = False, threading.Event()
        self.last = self._load()

    def _path(self):
        return core.STATE / "last_check.json"

    def _load(self):
        try:
            return json.loads(self._path().read_text())
        except (OSError, ValueError):
            return {}

    def _save(self):
        core.STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._path().write_text(json.dumps(self.last))

    def run(self):
        self.wake.wait(self.first_delay)
        while True:
            self.wake.clear()
            cfg = self.app.reload()
            if self.app.problem() is None:
                self.run_once()
                pause = cfg["check_every_minutes"] * 60
            else:
                pause = 60                                  # look for the key again in a minute
            self.wake.wait(pause)

    def run_once(self):
        self.running = True
        started, lines = time.time(), []
        try:
            p = subprocess.Popen(["/usr/bin/nice", "-n", "15", sys.executable, "-m", "badge_bridge", "check"],
                                 cwd=BRIDGE_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for line in p.stdout:
                line = line.rstrip()
                log("check:", line)
                lines.append(line)
            code = p.wait(timeout=60)
        except (OSError, subprocess.SubprocessError) as e:
            code, lines = -1, lines + [str(e)]
        finally:
            self.running = False
        self.last = {"started": started, "finished": time.time(), "exit": code, "result": (lines or [""])[-1][:300]}
        self._save()


class App:
    def __init__(self, cfg=None, immich_factory=None, keychain=None):
        self.cfg = cfg or env.config()
        self.photos = Photos(self.cfg, immich_factory)
        self.keychain = keychain or env.keychain_key
        self.checker = None
        self._fixed_cfg = cfg is not None                   # tests pass their own config

    def reload(self):
        if not self._fixed_cfg:
            try:
                self.cfg = env.config()
            except (OSError, ValueError) as e:
                log("config.json can't be read, keeping the last one:", e)
            self.photos.cfg = self.cfg
        return self.cfg

    def problem(self):
        """Why the bridge can't work yet, or None."""
        if not self.cfg.get("immich_url"):
            return f"immich_url isn't set in {core.CONFIG}"
        try:
            self.keychain()
        except ImmichError as e:
            return str(e)
        return None

    def health(self):
        h = {"ok": False, "problem": self.problem()}
        try:
            h.update(self.photos.status())
        except Exception as e:                              # a broken database shouldn't hide the rest
            h["problem"] = h["problem"] or f"photos.db: {e}"
        last = self.checker.last if self.checker else {}
        h["checking"] = bool(self.checker and self.checker.running)
        h["last_check"] = {"started": stamp(last.get("started")), "finished": stamp(last.get("finished")),
                           "exit": last.get("exit"), "result": last.get("result")} if last else None
        h["ok"] = h["problem"] is None and h.get("cleared", 0) > 0
        if h["problem"] is None and not h["ok"]:
            h["problem"] = "no photos cleared yet"
        return h


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "badge-photo-bridge/1"

        def log_message(self, fmt, *args):
            log(self.address_string(), fmt % args)

        # ----- replies -----
        def send(self, code, body=b"", ctype="application/json", headers=None):
            if isinstance(body, (dict, list)):
                body = (json.dumps(body, indent=1) + "\n").encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def error(self, code, msg, headers=None):
            self.send(code, {"error": msg}, headers=headers)

        def authorized(self):
            want = app.cfg.get("token") or ""
            got = self.headers.get("Authorization", "")
            if want and got.startswith("Bearer ") and hmac.compare_digest(got[7:].strip().encode(), want.encode()):
                return True
            self.error(401, "a valid token is needed", {"WWW-Authenticate": "Bearer"})
            return False

        # ----- routing -----
        def do_GET(self):
            self.route("GET")

        def do_POST(self):
            self.route("POST")

        def route(self, method):
            u = urlsplit(self.path)
            q = {k: v[-1] for k, v in parse_qs(u.query).items()}
            if self.command == "POST":
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    self.rfile.read(min(n, 4096))           # nothing is expected in the body
            routes = {("GET", "/health"): self.health, ("GET", "/frame"): self.frame,
                      ("POST", "/report"): self.report, ("GET", "/preview.png"): self.preview}
            handler = routes.get((method, u.path))
            if handler is None:
                known = {p for _, p in routes}
                return self.error(405 if u.path in known else 404,
                                  "wrong method" if u.path in known else "no such endpoint")
            if handler != self.health and not self.authorized():
                return
            app.reload()
            try:
                handler(q)
            except ValueError as e:
                self.error(400, str(e))
            except NothingToShow as e:
                self.error(503, f"nothing to show: {e}")
            except ImmichError as e:
                self.error(503, f"Immich: {e}")
            except BrokenPipeError:
                pass

        # ----- endpoints -----
        def health(self, q):
            self.send(200, app.health())

        def args(self, q):
            panel = q.get("panel", "b1")
            if panel not in frame.PANELS:
                raise ValueError("panel must be b1 or 84")
            badge = q.get("badge", "badge")
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", badge):
                raise ValueError("badge must be 1-32 letters, digits, - or _")
            return panel, badge

        def serve_frame(self, photo, panel, extra=None):
            fr = app.photos.frame(photo, panel)
            body = fr.planes()
            self.send(200, body, "application/octet-stream",
                      {"X-Photo-Id": photo["asset"]["id"], "X-Mixed": "1" if (panel == "b1" and fr.mixed) else "0",
                       "X-Utc-Offset": str(utc_offset_s()), "X-Status-Corner": fr.status_corner, **(extra or {})})

        def frame(self, q):
            panel, badge = self.args(q)
            d = q.get("dir", "next")
            if d not in ("next", "prev", "current"):
                raise ValueError("dir must be next, prev or current")
            self.serve_frame(app.photos.choose(badge, d), panel)

        def report(self, q):
            panel, badge = self.args(q)
            aid = q.get("id", "")
            tagged = app.photos.report(badge, aid)
            log(f"reported {aid}: " + ("tagged Screensaver/Badge" if tagged else "Immich unreachable, tag queued"))
            self.serve_frame(app.photos.choose(badge, "next"), panel, {"X-Reported": "tagged" if tagged else "queued"})

        def preview(self, q):
            panel, badge = self.args(q)
            red = q.get("red")
            red = None if red is None else min(1.0, max(0.0, float(red)))
            aid = q.get("id")
            if aid:
                photo = app.photos.preview_photo(aid)
                if not photo:
                    return self.error(404, "that photo isn't cleared, or may not be shown now")
            else:
                photo = app.photos.choose(badge, "current")
            fr = app.photos.frame(photo, panel, red)
            self.send(200, fr.png(), "image/png", {"X-Photo-Id": photo["asset"]["id"]})

    return Handler


def serve(app=None, host=None, port=None, checker=True):
    app = app or App()
    host = host or app.cfg.get("bind", "0.0.0.0")
    port = int(port if port is not None else app.cfg.get("port", 8765))
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    httpd.daemon_threads = True
    if checker:
        app.checker = Checker(app)
        app.checker.start()
    return app, httpd

"""The bridge's HTTP API, and the timers that run photo-screensaver's background check, Q1's scoring and Q2's
content questions.

  GET  /health                                   no token; counts only, no photo data
  GET  /frame?dir=next|prev|current&panel=b1|84  161 280 bytes: black plane, red plane (see frame.py)
  POST /report?id=<asset>&panel=b1|84            tags Screensaver/Badge, blocks it, answers like dir=next
  GET  /preview.png?id=<asset>&panel=b1|84       the dithered frame as a PNG (id defaults to the current photo)
  GET  /scores[?list=1]                          Q1: the score spread (and with list=1 every photo's scores)
  GET  /rate ...                                 Q1: the rating page (rate.py)

Everything but /health and /rate needs `Authorization: Bearer <token>` (the token is in the config file); /rate
needs the rating key once, then its cookie (which /scores accepts too). An optional `badge=<name>` keeps a
separate history per badge; it defaults to "badge". An optional `why=<reason>` (timer, b, a, boot, reset, ...)
says what made the badge ask; it's kept as feedback (Q1).
"""
import hmac, json, re, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import env, frame, rate, scoring
from .env import core
from .photos import ImmichError, NothingToShow, Photos, st_ids

BRIDGE_DIR = Path(__file__).resolve().parent.parent


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, file=sys.stderr, flush=True)


def utc_offset_s(t=None):
    """This Mac's offset from UTC now, in seconds east (the badge's clock runs in UTC)."""
    return time.localtime(t).tm_gmtoff


def stamp(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t)) if t else None


class Job(threading.Thread):
    """Runs `python -m badge_bridge <cmd>` as a niced subprocess a while after the last run finished, like the
    PC's systemd timer (OnUnitInactiveSec=10min). Waits quietly until the Immich key and address are set."""

    def __init__(self, app, cmd, every_key, first_delay=60):
        super().__init__(daemon=True, name=cmd)
        self.app, self.cmd, self.every_key, self.first_delay = app, cmd, every_key, first_delay
        self.running, self.wake = False, threading.Event()
        self.last = self._load()

    def _path(self):
        return core.STATE / f"last_{self.cmd}.json"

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
                pause = cfg[self.every_key] * 60
            else:
                pause = 60                                  # look for the key again in a minute
            self.wake.wait(pause)

    def run_once(self):
        self.running = True
        started, lines = time.time(), []
        try:
            p = subprocess.Popen(["/usr/bin/nice", "-n", "15", sys.executable, "-m", "badge_bridge", self.cmd],
                                 cwd=BRIDGE_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for line in p.stdout:
                line = line.rstrip()
                log(f"{self.cmd}:", line)
                lines.append(line)
            code = p.wait(timeout=60)
        except (OSError, subprocess.SubprocessError) as e:
            code, lines = -1, lines + [str(e)]
        finally:
            self.running = False
        self.last = {"started": started, "finished": time.time(), "exit": code, "result": (lines or [""])[-1][:300]}
        self._save()

    def summary(self):
        last = self.last
        return {"started": stamp(last.get("started")), "finished": stamp(last.get("finished")),
                "exit": last.get("exit"), "result": last.get("result")} if last else None


def Checker(app, first_delay=60):
    """photo-screensaver's background check (screen.run)."""
    return Job(app, "check", "check_every_minutes", first_delay)


def Scorer(app, first_delay=120):
    """Q1: measure newly cleared photos for the quality score (scorer.py)."""
    return Job(app, "score", "score_every_minutes", first_delay)


def Describer(app, first_delay=300):
    """Q2: ask the vision model what is in newly cleared photos (content.py), after the check and yielding to it."""
    return Job(app, "content", "content_every_minutes", first_delay)


class App:
    def __init__(self, cfg=None, immich_factory=None, keychain=None):
        self.cfg = cfg or env.config()
        self.photos = Photos(self.cfg, immich_factory)
        self.keychain = keychain or env.keychain_key
        self.checker = self.scorer = self.describer = None
        self.rater = rate.Rater(self)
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
        h["checking"] = bool(self.checker and self.checker.running)
        h["last_check"] = self.checker.summary() if self.checker else None
        try:
            h["quality"] = self.photos.quality_status()
        except Exception as e:                              # nor a broken quality.db
            h["quality"] = {"problem": str(e)}
        h["quality"]["scoring"] = bool(self.scorer and self.scorer.running)
        h["quality"]["last_score"] = self.scorer.summary() if self.scorer else None
        h["quality"]["describing"] = bool(self.describer and self.describer.running)
        h["quality"]["last_content"] = self.describer.summary() if self.describer else None
        h["ok"] = h["problem"] is None and h.get("cleared", 0) > 0
        if h["problem"] is None and not h["ok"]:
            h["problem"] = "no photos cleared yet"
        return h


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "badge-photo-bridge/1"

        def log_message(self, fmt, *args):
            log(self.address_string(), re.sub(r"([?&]key=)[^&\s]+", r"\1…", fmt % args))   # never log the rating key

        # ----- replies -----
        def send(self, code, body=b"", ctype="application/json", headers=None):
            if isinstance(body, (dict, list)):
                body = (json.dumps(body, indent=1) + "\n").encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            headers = {"Cache-Control": "no-store", **(headers or {})}
            for k, v in headers.items():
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

        def rate_ok(self, q):
            """The rating key, from ?key= or the cookie /rate?key= set."""
            return rate.key_ok(app.cfg, q.get("key")) or rate.key_ok(app.cfg, rate.cookie_key(self.headers.get("Cookie")))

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
                      ("POST", "/report"): self.report, ("GET", "/preview.png"): self.preview,
                      ("GET", "/scores"): self.scores,
                      ("GET", "/rate"): self.rate_page, ("GET", "/rate/next"): self.rate_next,
                      ("GET", "/rate/frame.png"): self.rate_frame, ("GET", "/rate/photo.jpg"): self.rate_photo,
                      ("POST", "/rate/label"): self.rate_label}
            handler = routes.get((method, u.path))
            if handler is None:
                known = {p for _, p in routes}
                return self.error(405 if u.path in known else 404,
                                  "wrong method" if u.path in known else "no such endpoint")
            app.reload()
            if u.path.startswith("/rate"):
                if not self.rate_ok(q):
                    if u.path == "/rate":
                        return self.send(401, rate.LOCKED.encode(), "text/html; charset=utf-8")
                    return self.error(401, "the rating key is needed")
            elif u.path == "/scores":
                if not self.rate_ok(q) and not self.authorized():
                    return
            elif handler != self.health and not self.authorized():
                return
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

        def why(self, q):
            """Q1: what made the badge ask (timer, b, a, boot, reset, ...), or None from a badge that doesn't say."""
            why = q.get("why")
            if why is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", why):
                raise ValueError("why must be 1-32 letters, digits, - or _")
            return why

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
            why = self.why(q)
            self.serve_frame(app.photos.choose(badge, d, why, record=True), panel)

        def report(self, q):
            panel, badge = self.args(q)
            why = self.why(q)
            aid = q.get("id", "")
            tagged = app.photos.report(badge, aid)
            log(f"reported {aid}: " + ("tagged Screensaver/Badge" if tagged else "Immich unreachable, tag queued"))
            self.serve_frame(app.photos.choose(badge, "next", why, record=True, reported=aid), panel,
                             {"X-Reported": "tagged" if tagged else "queued"})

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

        # ----- Q1: scores and the rating page -----
        def scores(self, q):
            book = app.photos.book()
            sc = book.scores()
            pool = {r[0] for r in st_ids(app.photos.st, app.photos.version)}
            sc = {a: s for a, s in sc.items() if a in pool}
            out = {"version": book.version, "model": scoring.load_model()["kind"], "cleared": len(pool),
                   "scored": len(sc), "epaper": scoring.histogram([s[0] for s in sc.values()]),
                   "combined": scoring.histogram([s[1] for s in sc.values()]),
                   **{k: v for k, v in app.photos.quality_status().items() if k in ("selection", "passing", "rated")}}
            if q.get("list") == "1":
                table = book.table()
                out["photos"] = [{"id": a, "epaper": s[0], "combined": s[1], **table[a]}
                                 for a, s in sorted(sc.items(), key=lambda kv: kv[1][1])]
            self.send(200, out)

        def rate_page(self, q):
            if q.get("key"):                                # remember the key, and take it out of the address bar
                return self.send(303, b"", "text/plain", {"Location": "/rate", "Set-Cookie": rate.set_cookie(q["key"])})
            self.send(200, rate.PAGE.encode(), "text/html; charset=utf-8")

        def rate_next(self, q):
            exclude = [x for x in q.get("exclude", "").split(",") if x][:100]
            aid = app.rater.next(exclude)
            self.send(200, {"id": aid, **app.rater.counts()})

        def rate_id(self, q):
            aid = q.get("id", "")
            if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", aid):
                raise ValueError("bad photo id")
            return aid

        def rate_frame(self, q):
            png = app.rater.frame_png(self.rate_id(q))
            if not png:
                return self.error(404, "that photo isn't cleared, or may not be shown now")
            self.send(200, png, "image/png", {"Cache-Control": "private, max-age=3600"})

        def rate_photo(self, q):
            jpeg = app.rater.thumb(self.rate_id(q))
            if not jpeg:
                return self.error(404, "that photo isn't cleared, or may not be shown now")
            self.send(200, jpeg, "image/jpeg")

        def rate_label(self, q):
            self.send(200, app.rater.label(self.rate_id(q), q.get("label", "")))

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
        app.scorer = Scorer(app)
        app.scorer.start()
        app.describer = Describer(app)
        app.describer.start()
    return app, httpd

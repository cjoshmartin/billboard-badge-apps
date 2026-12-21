#!/usr/bin/env python3
"""Stub frame server for the Photos app (phase A1): the B1 bridge's HTTP API,
serving synthetic test frames instead of Immich photos.

    .venv/bin/python bridge/stub_server.py                       # port 8766, token from secrets/photos.json
    .venv/bin/python bridge/stub_server.py --port 8770 --token T
    .venv/bin/python bridge/stub_server.py --save-png /tmp/stub  # write each frame as a PNG and exit

API (the B1 contract, docs/phases/B1-bridge.md):

* GET /frame?dir=next|prev|current&panel=b1|84[&badge=<name>] -> 161 280 bytes, the black
  plane then the red plane, 960x672 MONO_HLSB (most significant bit = leftmost
  pixel, 120 bytes a row), bit 1 = ink. Gray (panel=b1 only) sets both bits.
  Headers: X-Photo-Id, X-Mixed: 1|0 (1 only when a b1 frame has gray).
  Defaults: dir=next, panel=b1. Each badge name has its own position.
* POST /report?id=<photo id> -> remembers the report, then answers like next,
  plus X-Reported: tagged (the real bridge says queued when Immich is down).
* With --unavailable, /frame and /report answer 503 with a JSON error, as the
  real bridge does when it has nothing to serve.
* GET /health -> {"ok": true, "stub": true, ...}, no token needed.
* Everything else needs "Authorization: Bearer <token>" (401 without it).

Extra, optional: X-Utc-Offset (seconds east of UTC, this Mac's local time) so
the badge can print local times. The badge works without it (UTC). And
X-Status-Corner: tl|tr|bl|br, where the badge draws its battery and
next-refresh label (S1); each stub frame names a different free corner, so a
framebuffer dump shows the badge followed it (top right without it).

Frames are drawn fresh on each request with a counter and the time on them, so
every refresh looks different. Needs Pillow (tools/requirements.txt).
"""

import argparse
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PIL import Image, ImageDraw, ImageFont

W, H = 960, 672
PLANE_BYTES = W * H // 8
FRAME_BYTES = 2 * PLANE_BYTES
WHITE, BLACK, RED, GRAY = 0, 1, 2, 3
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "secrets" / "photos.json"
DEFAULT_PORT = 8766  # the real bridge (B1) has 8765, so both can run on one Mac

BAYER4 = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))


def _font(size):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


# ---------------------------------------------------------------- frames
# Each frame is an "L" image whose values are kinds: 0 white, 1 black, 2 red, 3 gray.


def _label(d, text, y=12, kind=BLACK, size=28):
    d.rectangle((0, y - 6, W, y + size + 6), fill=WHITE)
    d.text((16, y), text, fill=kind, font=_font(size))


def frame_gradient(n, stamp):
    img = Image.new("L", (W, H), WHITE)
    px = img.load()
    # Top: white -> gray -> black ramp, ordered dither between neighbours.
    # Bottom: white -> red ramp.
    for y in range(60, 360):
        for x in range(W):
            t = x * 32 // W  # 0..31
            th = BAYER4[y & 3][x & 3]
            if t < 16:
                px[x, y] = GRAY if t > th else WHITE
            else:
                px[x, y] = BLACK if t - 16 > th else GRAY
    for y in range(380, 620):
        for x in range(W):
            t = x * 16 // W
            px[x, y] = RED if t > BAYER4[y & 3][x & 3] else WHITE
    d = ImageDraw.Draw(img)
    _label(d, "stub-gradient  #%d  %s" % (n, stamp))
    _label(d, "gray ramp (top), red ramp (bottom)", y=630, size=22)
    return img


def frame_checker(n, stamp):
    img = Image.new("L", (W, H), WHITE)
    d = ImageDraw.Draw(img)
    s = 48
    for j in range(1, H // s):
        for i in range(W // s):
            d.rectangle((i * s, j * s, i * s + s - 1, j * s + s - 1), fill=(i + j) % 4)
    _label(d, "stub-checker  #%d  %s" % (n, stamp))
    return img


def frame_text(n, stamp):
    img = Image.new("L", (W, H), WHITE)
    d = ImageDraw.Draw(img)
    d.text((60, 120), "Photos stub", fill=BLACK, font=_font(120))
    d.text((60, 300), "frame #%d" % n, fill=RED, font=_font(96))
    d.text((60, 450), stamp, fill=GRAY, font=_font(72))
    d.rectangle((0, 0, W - 1, H - 1), outline=BLACK, width=6)
    return img


def frame_orientation(n, stamp):
    """Bit-order and edge check: 1-px lines at x = 0, 7, 8 and 959, y = 0 and
    671; a red block in the top-left corner; 'LEFT' on the left."""
    img = Image.new("L", (W, H), WHITE)
    d = ImageDraw.Draw(img)
    for x in (0, 7, 8, W - 1):
        d.line((x, 0, x, H - 1), fill=BLACK)
    d.line((0, 0, W - 1, 0), fill=BLACK)
    d.line((0, H - 1, W - 1, H - 1), fill=BLACK)
    d.rectangle((16, 16, 79, 79), fill=RED)
    d.rectangle((W - 80, H - 80, W - 17, H - 17), fill=GRAY)
    d.text((100, 280), "LEFT", fill=BLACK, font=_font(100))
    d.text((640, 280), "RIGHT", fill=RED, font=_font(100))
    for i, kind in enumerate((WHITE, BLACK, RED, GRAY)):
        d.rectangle((100 + i * 190, 450, 270 + i * 190, 560), fill=kind, outline=BLACK)
    _label(d, "stub-orientation  #%d  %s" % (n, stamp), y=100)
    return img


FRAMES = (
    ("stub-gradient", frame_gradient),
    ("stub-checker", frame_checker),
    ("stub-text", frame_text),
    ("stub-orientation", frame_orientation),
)
# X-Status-Corner for each frame: a corner that's free of the frame's own marks
STATUS_CORNERS = {"stub-gradient": "br", "stub-checker": "tr", "stub-text": "br", "stub-orientation": "bl"}


def kinds_to_planes(img, panel="b1"):
    """Kinds image -> (black plane, red plane, mixed). On an '84 panel (no
    gray) gray becomes a 50 % black checker."""
    if panel != "b1":
        px = img.load()
        img = img.copy()
        out = img.load()
        for y in range(H):
            for x in range(W):
                if px[x, y] == GRAY:
                    out[x, y] = BLACK if (x + y) & 1 else WHITE
    lut_black = [255 if k in (BLACK, GRAY) else 0 for k in range(256)]
    lut_red = [255 if k in (RED, GRAY) else 0 for k in range(256)]
    # Mode "1" packs MSB-first, 120 bytes a row; 255 -> bit 1 (ink)
    black = img.point(lut_black).convert("1", dither=Image.Dither.NONE).tobytes()
    red = img.point(lut_red).convert("1", dither=Image.Dither.NONE).tobytes()
    assert len(black) == len(red) == PLANE_BYTES
    mixed = panel == "b1" and any(k == GRAY for _, k in img.getcolors(256))
    return black, red, mixed


def planes_to_png(black, red, path):
    """For checking on the Mac: white, black, red, gray."""
    img = Image.new("RGB", (W, H))
    b = Image.frombytes("1", (W, H), black).load()
    r = Image.frombytes("1", (W, H), red).load()
    out = img.load()
    colours = {(0, 0): (255, 255, 255), (1, 0): (0, 0, 0), (0, 1): (200, 0, 0), (1, 1): (128, 128, 128)}
    for y in range(H):
        for x in range(W):
            out[x, y] = colours[(1 if b[x, y] else 0, 1 if r[x, y] else 0)]
    img.save(path)


# ---------------------------------------------------------------- server


class Stub:
    def __init__(self, token, unavailable=False):
        self.token = token
        self.unavailable = unavailable
        self.idx = {}  # badge name -> frame index
        self.served = 0
        self.reported = []
        self.lock = threading.Lock()

    def pick(self, direction, badge=""):
        with self.lock:
            i = self.idx.get(badge, 0)
            if direction == "next":
                i = (i + 1) % len(FRAMES)
            elif direction == "prev":
                i = (i - 1) % len(FRAMES)
            self.idx[badge] = i
            self.served += 1
            return i, self.served

    def render(self, idx, n, panel):
        name, fn = FRAMES[idx]
        stamp = time.strftime("%H:%M:%S")
        black, red, mixed = kinds_to_planes(fn(n, stamp), panel)
        return name, black + red, mixed


def utc_offset_s():
    t = time.localtime()
    return t.tm_gmtoff if hasattr(t, "tm_gmtoff") else -time.timezone


class Handler(BaseHTTPRequestHandler):
    server_version = "badge-photo-stub/1"
    protocol_version = "HTTP/1.0"
    stub: Stub = None  # set by make_server

    def log_message(self, fmt, *args):
        print("%s %s" % (time.strftime("%H:%M:%S"), fmt % args), flush=True)

    def _send(self, code, body=b"", ctype="application/json", headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj).encode())

    def _authed(self):
        want = "Bearer " + self.stub.token
        if self.headers.get("Authorization", "") == want and self.stub.token:
            return True
        self._send(401, b'{"error": "token"}', headers={"WWW-Authenticate": "Bearer"})
        return False

    def _frame(self, direction, panel, badge="", extra=None):
        if self.stub.unavailable:
            return self._json(503, {"error": "stub: --unavailable (nothing to serve)"})
        idx, n = self.stub.pick(direction, badge)
        name, body, mixed = self.stub.render(idx, n, panel)
        assert len(body) == FRAME_BYTES
        photo_id = "%s-%d" % (name, idx)
        print("  -> %s (dir=%s panel=%s badge=%s mixed=%d)" % (photo_id, direction, panel, badge, mixed),
              flush=True)
        headers = {
            "X-Photo-Id": photo_id,
            "X-Mixed": "1" if mixed else "0",
            "X-Utc-Offset": str(utc_offset_s()),
            "X-Status-Corner": STATUS_CORNERS[name],
        }
        headers.update(extra or {})
        self._send(200, body, "application/octet-stream", headers)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        if u.path == "/health":
            return self._json(200, {"ok": True, "stub": True, "frames": len(FRAMES),
                                    "served": self.stub.served, "reported": len(self.stub.reported)})
        if not self._authed():
            return
        if u.path == "/frame":
            direction = q.get("dir", "next")
            panel = q.get("panel", "b1")
            if direction not in ("next", "prev", "current") or panel not in ("b1", "84"):
                return self._json(400, {"error": "dir must be next|prev|current, panel b1|84"})
            return self._frame(direction, panel, q.get("badge", ""))
        return self._json(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(n)
        if not self._authed():
            return
        if u.path == "/report":
            if not q.get("id"):
                return self._json(400, {"error": "id required"})
            panel = q.get("panel", "b1")
            if panel not in ("b1", "84"):
                return self._json(400, {"error": "panel b1|84"})
            if not self.stub.unavailable:
                self.stub.reported.append(q["id"])
                print("  reported %s" % q["id"], flush=True)
            return self._frame("next", panel, q.get("badge", ""), {"X-Reported": "tagged"})
        return self._json(404, {"error": "not found"})


def make_server(host, port, token, unavailable=False):
    handler = type("StubHandler", (Handler,), {"stub": Stub(token, unavailable)})
    return ThreadingHTTPServer((host, port), handler)


def load_config(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(DEFAULT_CONFIG), help="the badge's photos.json (token, url)")
    ap.add_argument("--token", default=os.environ.get("STUB_TOKEN"))
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, help="default %d (B1's bridge uses 8765)" % DEFAULT_PORT)
    ap.add_argument("--unavailable", action="store_true", help="answer 503 to /frame and /report")
    ap.add_argument("--save-png", metavar="DIR", help="write each frame as a PNG and exit")
    args = ap.parse_args()

    if args.save_png:
        out = Path(args.save_png)
        out.mkdir(parents=True, exist_ok=True)
        for i, (name, fn) in enumerate(FRAMES):
            black, red, mixed = kinds_to_planes(fn(i, "12:34:56"))
            planes_to_png(black, red, out / ("%s.png" % name))
            print(out / ("%s.png" % name), "mixed" if mixed else "")
        return

    cfg = load_config(args.config)
    token = args.token or cfg.get("token")
    if not token:
        raise SystemExit("No token: pass --token or put one in %s" % args.config)
    port = args.port or DEFAULT_PORT
    srv = make_server(args.host, port, token, args.unavailable)
    print("Stub frame server on %s:%d (%d frames%s)" % (
        args.host, port, len(FRAMES), ", answering 503" if args.unavailable else ""), flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()

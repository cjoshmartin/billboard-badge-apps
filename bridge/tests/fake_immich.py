"""A small stand-in for Immich (and Ollama's /api/chat), served on 127.0.0.1 so the real `core.Immich` client is
used in tests. Only the calls photo-screensaver makes are answered. Photos are made up with Pillow."""
import io, json, re, threading, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from PIL import Image, ImageDraw


def jpeg(color=(120, 140, 160), size=(1440, 1080), face=None):
    im = Image.new("RGB", size, color)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, size[0] // 3, size[1] // 3), fill=(200, 30, 30))       # some red
    d.ellipse((size[0] // 2, size[1] // 2, size[0] // 2 + 200, size[1] // 2 + 200), fill=(30, 30, 30))
    if face:
        d.ellipse(face, fill=(230, 190, 160))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=85)
    return out.getvalue()


class FakeImmich:
    def __init__(self):
        self.assets, self.faces, self.ocr, self.jpegs = {}, {}, {}, {}
        self.people = {}
        self.tags = {}                  # id -> value
        self.tag_assets = {}            # tag id -> set of asset ids
        self.albums = {}                # album id -> set of asset ids
        self.albums_forbidden = False   # answer 403 to /albums, as for a key without album.read
        self.calls = []
        self.fail = False               # answer 503 to everything, as if Immich were down
        self.vision_answer = {"nudity": "no", "smoking": "no", "middle_finger": "no", "payment_card": "no",
                              "private_document": "no", "people": 1, "screenshot": "no", "pets": 0}
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    # ----- setting up photos -----
    def person(self, name, hidden=False):
        pid = str(uuid.uuid4())
        self.people[pid] = {"id": pid, "name": name, "isHidden": hidden}
        return pid

    def add(self, people=(), text="", size=(1440, 1080), taken="2026-06-01T12:00:00.000Z", favorite=False,
            rating=None, color=(120, 140, 160)):
        aid = str(uuid.uuid4())
        self.assets[aid] = {"id": aid, "type": "IMAGE", "visibility": "timeline", "isTrashed": False,
                            "isOffline": False, "isArchived": False, "thumbhash": "th-" + aid[:8],
                            "fileCreatedAt": taken, "tags": [], "people": [], "isFavorite": favorite,
                            "exifInfo": {"exifImageWidth": size[0], "exifImageHeight": size[1], "rating": rating}}
        faces = []
        w, h = size
        for n, pid in enumerate(people):
            x = int(w * (0.3 + 0.2 * n))
            faces.append({"id": str(uuid.uuid4()), "imageWidth": w // 2, "imageHeight": h // 2,
                          "boundingBoxX1": x // 2, "boundingBoxY1": h // 10, "boundingBoxX2": x // 2 + w // 20,
                          "boundingBoxY2": h // 10 + h // 15, "person": pid})
        self.faces[aid] = faces
        self.ocr[aid] = [{"text": t} for t in text.split()] if text else []
        self.jpegs[aid] = jpeg(color=color, size=size)
        return aid

    def album(self, *aids):
        alb = str(uuid.uuid4())
        self.albums[alb] = set(aids)
        return alb

    def set_hidden(self, pid, hidden=True):
        self.people[pid]["isHidden"] = hidden

    def tagged(self, aid):
        return [self.tags[t] for t, ids in self.tag_assets.items() if aid in ids]

    def _asset(self, aid):
        a = dict(self.assets[aid])
        a["tags"] = [{"id": t, "value": self.tags[t]} for t, ids in self.tag_assets.items() if aid in ids]
        a["people"] = [dict(self.people[f["person"]]) for f in self.faces[aid] if f["person"]]
        return a

    def _faces(self, aid):
        return [{**f, "person": dict(self.people[f["person"]]) if f["person"] else None} for f in self.faces[aid]]

    # ----- HTTP -----
    def _handler(fake):
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, code, body, ctype="application/json"):
                if not isinstance(body, bytes):
                    body = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(n)) if n else None

            def handle_any(self, method):
                u = urlsplit(self.path)
                q = parse_qs(u.query)
                path = u.path
                data = self.body() if method in ("POST", "PUT", "DELETE") else None
                fake.calls.append((method, path, data))
                if path == "/api/chat":                                     # Ollama
                    return self.reply(200, {"message": {"content": json.dumps(fake.vision_answer)}})
                if fake.fail:
                    return self.reply(503, {"message": "down"})
                if self.headers.get("x-api-key") != "test-key":
                    return self.reply(401, {"message": "bad key"})
                if m := re.fullmatch(r"/api/assets/([^/]+)", path):
                    aid = m[1]
                    return self.reply(200, fake._asset(aid)) if aid in fake.assets else self.reply(404, {})
                if m := re.fullmatch(r"/api/assets/([^/]+)/ocr", path):
                    return self.reply(200, fake.ocr.get(m[1], []))
                if m := re.fullmatch(r"/api/assets/([^/]+)/thumbnail", path):
                    return self.reply(200, fake.jpegs[m[1]], "image/jpeg")
                if path == "/api/faces":
                    return self.reply(200, fake._faces(q["id"][0]))
                if path == "/api/albums" and method == "GET":
                    if fake.albums_forbidden:
                        return self.reply(403, {"message": "Missing required permission: album.read"})
                    aid = q.get("assetId", [None])[0]
                    return self.reply(200, [{"id": a, "albumName": "x"} for a, ids in fake.albums.items()
                                            if aid is None or aid in ids])
                if path == "/api/people":
                    return self.reply(200, {"people": list(fake.people.values()), "hasNextPage": False})
                if path == "/api/tags" and method == "GET":
                    return self.reply(200, [{"id": t, "value": v} for t, v in fake.tags.items()])
                if path == "/api/tags" and method == "PUT":
                    out = []
                    for value in data["tags"]:
                        tid = next((t for t, v in fake.tags.items() if v == value), None)
                        if tid is None:
                            tid = str(uuid.uuid4())
                            fake.tags[tid] = value
                        out.append({"id": tid, "value": value})
                    return self.reply(200, out)
                if (m := re.fullmatch(r"/api/tags/([^/]+)/assets", path)) and method == "PUT":
                    s = fake.tag_assets.setdefault(m[1], set())
                    out = []
                    for aid in data["ids"]:
                        out.append({"id": aid, "success": aid not in s} | ({} if aid not in s else {"error": "duplicate"}))
                        s.add(aid)
                    return self.reply(200, out)
                if path == "/api/search/random":
                    f = data.get("filter", {})
                    skip_people = set(f.get("personIds", {}).get("none", []))
                    skip_tags = set(f.get("tagIds", {}).get("none", []))
                    out = []
                    for aid in fake.assets:
                        a = fake._asset(aid)
                        if {p["id"] for p in a["people"]} & skip_people or {t["id"] for t in a["tags"]} & skip_tags:
                            continue
                        out.append({"id": aid, "thumbhash": a["thumbhash"]})
                    return self.reply(200, out[:data.get("size", 12)])
                return self.reply(404, {"message": "not faked: " + path})

            def do_GET(self):
                self.handle_any("GET")

            def do_POST(self):
                self.handle_any("POST")

            def do_PUT(self):
                self.handle_any("PUT")

            def do_DELETE(self):
                self.handle_any("DELETE")
        return H

"""Q2: what is in each photo, asked of the local vision model (the one the check already uses), as features for
the quality score.

Josh's ratings turned out to be about content (who or what is in the photo), not about how it dithers. The
check (photo-screensaver's core) already asks every photo two content questions, whether it's a screenshot
(those aren't cleared) and how many pets are in it, and keeps the answers in photos.db; `pets()` reads them, and
nothing here asks them again. This asks only what the check doesn't: a one-line caption, the main subject, how
many people, posed or candid, faces clear, blurry, badly exposed, an accidental or throwaway shot, and a 1-10
"would a family want this on a picture frame". The answers become numeric features (`features()`) that
`calibrate` weighs against the rest. The caption comes first so the model says what it sees before it judges;
it isn't a feature (a probe on caption embeddings added nothing to the answers), and it never leaves this Mac.

The answers are kept in quality.db per photo and per `version()` (the model plus the prompt), so a run only asks
about photos it hasn't asked about with this model and prompt. They stay on this Mac, like everything else in
the state dir. The model is shared with the check, which comes first: a question is never started while the check
runs or is about to (`Asker.wait_for_check`), so the two don't ask the model at the same time.
"""
import base64, fcntl, hashlib, http.client, io, json, time, urllib.parse

from PIL import Image

from .env import core

PROMPT_REV = 2                  # bump with any change below that should ask every photo again
SIDE = 768                      # the photo goes with its long side at most this (same answers as 1440, ~20% sooner)
SUBJECTS = ("person", "couple", "group", "child", "landscape", "city", "building", "food", "object", "document",
            "other")
EXPOSURE = ("good", "dark", "bright")
YES_NO = {"type": "string", "enum": ["no", "yes"]}

PROMPT = """You help choose photos for a digital picture frame in a family home. Look at the whole photo and \
answer:
caption: one short sentence saying what the photo shows.
subject: the main subject. person: one adult or teenager; couple: two people; group: three or more people; \
child: mainly a baby or young child; landscape: nature, sky, sea or mountains; city: streets or a skyline; \
building: a building or a room; food: food or drink; object: a thing; document: paper, a sign, a whiteboard or \
a page; other: anything else.
people: how many people can be seen?
posed: are the people posing for the camera? (no if there are none)
faces_clear: are their faces clearly visible, sharp and facing the camera? (no if there are none)
blurry: is the photo blurry, shaky or out of focus?
exposure: is it well exposed, too dark, or too bright?
accidental: does it look accidental or like a throwaway shot: a pocket or floor shot, a finger over the lens, \
a photo taken only to remember something (a receipt, a label, a parking spot, a product), or a test shot?
frame: from 1 to 10, how much would a family want this photo on a picture frame at home? 1: not at all, \
10: a treasured memory or a beautiful picture."""

SCHEMA = {"type": "object",
          "required": ["caption", "subject", "people", "posed", "faces_clear", "blurry", "exposure", "accidental",
                       "frame"],
          "properties": {"caption": {"type": "string"},
                         "subject": {"type": "string", "enum": list(SUBJECTS)},
                         "people": {"type": "integer"},
                         "posed": YES_NO, "faces_clear": YES_NO, "blurry": YES_NO,
                         "exposure": {"type": "string", "enum": list(EXPOSURE)},
                         "accidental": YES_NO,
                         "frame": {"type": "integer"}}}

YES_NO_KEYS = ("posed", "faces_clear", "blurry", "accidental")


def version(cfg):
    """Answers are kept per model and prompt: changing either asks every photo again."""
    model = cfg.get("content_model") or cfg["vision_model"]
    src = repr((PROMPT_REV, model, PROMPT, SCHEMA, SIDE)).encode()
    return f"c{PROMPT_REV}-" + hashlib.sha256(src).hexdigest()[:8]


def shrink(jpeg, side=SIDE):
    """The photo with its long side at most `side`, as JPEG (the model reads it as well and much sooner)."""
    im = Image.open(io.BytesIO(jpeg))
    if max(im.size) <= side:
        return jpeg
    im = im.convert("RGB")
    im.thumbnail((side, side), Image.LANCZOS)
    out = io.BytesIO()
    im.save(out, "JPEG", quality=88)
    return out.getvalue()


def ask(cfg, jpeg, timeout=300):
    """The model's raw answer (a dict, as it gave it) for one photo. Raises OSError when Ollama can't be reached
    or answers with an error, ValueError when the answer isn't JSON."""
    model = cfg.get("content_model") or cfg["vision_model"]
    body = json.dumps({"model": model, "stream": False, "think": False, "format": SCHEMA,
                       "options": {"temperature": 0, "num_predict": 300},
                       "messages": [{"role": "user", "content": PROMPT,
                                     "images": [base64.b64encode(shrink(jpeg)).decode()]}]})
    u = urllib.parse.urlsplit(cfg["vision_url"])
    c = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    try:
        c.request("POST", "/api/chat", body, {"Content-Type": "application/json"})
        r = c.getresponse()
        data = r.read()
    except (http.client.HTTPException, ConnectionError) as e:
        raise OSError(f"vision model: {e}")
    finally:
        c.close()
    if r.status != 200:
        raise OSError(f"vision model: HTTP {r.status} {data[:200]!r}")
    try:
        answer = json.loads(json.loads(data)["message"]["content"])
    except (KeyError, TypeError) as e:
        raise ValueError(f"no answer in the reply: {e!r}")
    if not isinstance(answer, dict):
        raise ValueError("the answer isn't a JSON object")
    return answer


# ----- the answer as features ---------------------------------------------------------------------------------
def _yes_no(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        v = v.strip().lower()
        if v in ("yes", "true", "y"):
            return True
        if v in ("no", "false", "n", "none"):
            return False
    return None


def _int(v, lo, hi):
    if isinstance(v, bool):
        return None
    if isinstance(v, str):
        v = v.strip()
        if not v.lstrip("-").isdigit():
            return None
        v = int(v)
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if not isinstance(v, int):
        return None
    return max(lo, min(hi, v))


def _enum(v, allowed):
    if isinstance(v, str) and v.strip().lower() in allowed:
        return v.strip().lower()
    return None


def parse(answer):
    """The model's answer, checked: every field present, with None for one that's missing or makes no sense
    (so a partial answer still gives what it can). `ok` is False when nothing usable came back."""
    a = answer if isinstance(answer, dict) else {}
    out = {"subject": _enum(a.get("subject"), SUBJECTS),
           "people": _int(a.get("people"), 0, 50),
           "exposure": _enum(a.get("exposure"), EXPOSURE),
           "frame": _int(a.get("frame"), 1, 10)}
    out.update({k: _yes_no(a.get(k)) for k in YES_NO_KEYS})
    cap = a.get("caption")
    out["caption"] = cap.strip()[:300] if isinstance(cap, str) and cap.strip() else None
    out["ok"] = any(v is not None for k, v in out.items() if k != "caption")
    return out


# The features calibrate weighs. A missing answer is None, which the score treats as a typical photo.
SUBJECT_FEATURES = tuple(f"is_{s}" for s in SUBJECTS)
FEATURES = SUBJECT_FEATURES + ("people_n", "posed", "faces_clear", "blurry", "bad_exposure", "accidental", "frame")


def features(parsed):
    """{feature: number or None} from a parse()d answer (all None when there's no usable answer)."""
    p = parsed or {}
    if not p.get("ok"):
        return dict.fromkeys(FEATURES)
    subject = p.get("subject")
    out = {f"is_{s}": (None if subject is None else int(subject == s)) for s in SUBJECTS}
    b = lambda v: None if v is None else int(v)
    out.update({"people_n": None if p.get("people") is None else min(5, p["people"]),
                "posed": b(p.get("posed")), "faces_clear": b(p.get("faces_clear")), "blurry": b(p.get("blurry")),
                "bad_exposure": None if p.get("exposure") is None else int(p["exposure"] != "good"),
                "accidental": b(p.get("accidental")), "frame": p.get("frame")})
    return out


# ----- the background run -------------------------------------------------------------------------------------
def check_running(state=None):
    """Whether photo-screensaver's check holds its lock now. It shares the vision model, and it comes first: it
    decides what may be shown at all. (The lock is only tried for a moment; the check itself never waits on it.)"""
    try:
        f = open((state or core.STATE) / "screen.lock", "a")
    except OSError:
        return False
    with f:
        try:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
        return False


def check_pets(db, cfg):
    """{id: pets} from the check's own answers in photos.db (photo-screensaver's core asks every photo how many
    pets are in it), for the photos it has asked; nothing here asks again."""
    if not hasattr(core, "extra_version"):
        return {}
    try:
        return {r[0]: r[1] or 0 for r in db.execute("SELECT id, pets FROM checked WHERE extras=?",
                                                     (core.extra_version(cfg),))}
    except Exception:                       # a photos.db from before the pets question
        return {}


def check_due(cfg, state=None, now=None, margin=90):
    """Whether the check's timer is about to start it (it runs `check_every_minutes` after the last run finished,
    see server.Job): a content question isn't started then, so the two never ask the model at the same time."""
    try:
        last = json.loads(((state or core.STATE) / "last_check.json").read_text())
        nxt = last["finished"] + cfg.get("check_every_minutes", 10) * 60
    except (OSError, ValueError, KeyError, TypeError):
        return False
    now = time.time() if now is None else now
    return nxt - margin <= now <= nxt + 2 * margin


class Asker:
    """Asks the model about every cleared photo that has no answer for this version yet, one at a time, waiting
    while the check runs. Stops after `minutes` (the server's timer starts it again later) or when Ollama or
    Immich can't be reached."""

    def __init__(self, cfg, im, qs, st, log=print, ask=ask, check_running=check_running, check_due=check_due,
                 sleep=time.sleep):
        self.cfg, self.im, self.qs, self.st, self.log = cfg, im, qs, st, log
        self._ask, self._check_running, self._check_due, self._sleep = ask, check_running, check_due, sleep
        self.version = version(cfg)
        self.waits = 0

    def wait_for_check(self, until):
        """Wait while the check runs or is about to. False if that outlasts this run."""
        while self._check_running() or self._check_due(self.cfg):
            self.waits += 1
            if time.monotonic() > until:
                return False
            self._sleep(5)
        return True

    def run(self, limit=None, minutes=60):
        from .scorer import cleared_ids
        rows = cleared_ids(self.st, core.check_version(self.cfg))
        todo = [(aid, th) for aid, th in rows if not self.qs.has_content(aid, self.version, th)]
        todo.sort(key=lambda r: hashlib.sha1(r[0].encode()).digest())  # a fixed shuffle: any part is a fair sample
        if limit is not None:
            todo = todo[:limit]
        end, t0 = time.monotonic() + minutes * 60, time.time()
        done = gone = unreadable = 0
        secs, stop = [], None
        for i, (aid, th) in enumerate(todo, 1):
            if time.monotonic() > end:
                stop = f"stopped after {minutes} minutes"
                break
            if not self.wait_for_check(end):
                stop = "the check ran until the end of this run"
                break
            try:
                asset = self.im.asset(aid)
                if asset.get("thumbhash") != th:
                    gone += 1                       # edited since it was cleared: the frame won't serve it either
                    continue
                jpeg = self.im.preview(aid)
            except core.ImmichError as e:
                if e.status in (400, 404):
                    gone += 1
                    continue
                stop = f"Immich: {e}"
                break
            t = time.monotonic()
            try:
                answer = self._ask(self.cfg, jpeg)
            except ValueError as e:                 # not JSON: kept, so the same photo isn't asked again and again
                answer = {"_unreadable": str(e)[:200]}
                unreadable += 1
            except OSError as e:
                stop = f"the vision model can't be reached: {e}"
                break
            dt = time.monotonic() - t
            secs.append(dt)
            self.qs.put_content(aid, self.version, th, answer, round(dt, 2))
            done += 1
            if i % 25 == 0:
                self.log(f"{i} of {len(todo)} asked ({time.time() - t0:.0f} s, {sum(secs) / len(secs):.1f} s a photo)")
        have = sum(1 for aid, th in rows if self.qs.has_content(aid, self.version, th))
        per = f", {sum(secs) / len(secs):.1f} s a photo" if secs else ""
        self.log(f"described {done} photos ({gone} changed or gone, {unreadable} unreadable) in "
                 f"{time.time() - t0:.0f} s{per}; {have} of {len(rows)} cleared photos described"
                 + (f"; {stop}" if stop else ""))
        return 1 if stop and stop.startswith(("Immich", "the vision model")) else 0


def run(cfg, limit=None, minutes=60, log=print):
    """The command: one run at a time, and nothing when `content_score` is off."""
    if not cfg.get("content_score", True):
        log("content_score is off in the config; nothing to do")
        return 0
    from .qstore import QualityStore
    core.STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(core.STATE / "content.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            log("another content run is going; not starting a second")
            return 0
        im = core.Immich(cfg["immich_url"], core.api_key())
        return Asker(cfg, im, QualityStore(), core.Store(), log=log).run(limit, minutes)

"""Q1's record: e-paper features, Immich signals, Josh's ratings and the badge's feedback, by photo id; and Q2's
answers from the vision model about what is in each photo.

It lives in `quality.db` next to photo-screensaver's `photos.db` in the bridge's state dir, never in git.
photos.db's schema is the submodule's, so nothing is added to it.
"""
import json, sqlite3, threading, time

from .env import core

QUICK_SKIP_S = 10 * 60          # a "next" this soon after a photo was served is a skip (an hourly wake isn't)
LABELS = ("good", "bad", "skip")


class QualityStore:
    def __init__(self, path=None):
        path = path or core.STATE / "quality.db"
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = threading.RLock()       # one connection, shared by the server's threads
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS features(id TEXT PRIMARY KEY, version TEXT, thumbhash TEXT, feats TEXT,
                at REAL);
            CREATE TABLE IF NOT EXISTS signals(id TEXT PRIMARY KEY, sig TEXT, at REAL);
            CREATE TABLE IF NOT EXISTS labels(id TEXT PRIMARY KEY, label TEXT, at REAL);
            CREATE TABLE IF NOT EXISTS events(n INTEGER PRIMARY KEY, at REAL, badge TEXT, kind TEXT, why TEXT,
                id TEXT, from_id TEXT, dt REAL, since REAL);
            CREATE TABLE IF NOT EXISTS content(id TEXT, version TEXT, thumbhash TEXT, answer TEXT, secs REAL,
                at REAL, PRIMARY KEY(id, version));
        """)

    def _x(self, sql, args=()):
        """Run one statement and fetch everything, under the lock."""
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    # ----- e-paper features -----
    def has_features(self, aid, version, thumbhash):
        return bool(self._x("SELECT 1 FROM features WHERE id=? AND version=? AND thumbhash IS ?",
                            (aid, version, thumbhash)))

    def put_features(self, aid, version, thumbhash, feats):
        self._x("INSERT OR REPLACE INTO features VALUES(?,?,?,?,?)",
                (aid, version, thumbhash, json.dumps(feats), time.time()))

    def features(self, version):
        return {r[0]: json.loads(r[1]) for r in self._x("SELECT id, feats FROM features WHERE version=?", (version,))}

    # ----- Q2: the vision model's answers (content.py), per photo and per model and prompt -----
    def has_content(self, aid, version, thumbhash):
        return bool(self._x("SELECT 1 FROM content WHERE id=? AND version=? AND thumbhash IS ?",
                            (aid, version, thumbhash)))

    def put_content(self, aid, version, thumbhash, answer, secs=None):
        self._x("INSERT OR REPLACE INTO content VALUES(?,?,?,?,?,?)",
                (aid, version, thumbhash, json.dumps(answer), secs, time.time()))

    def content(self, version):
        """{id: the model's raw answer} for this version."""
        return {r[0]: json.loads(r[1]) for r in self._x("SELECT id, answer FROM content WHERE version=?", (version,))}

    def content_secs(self, version):
        """How long the model took per photo, for the ones timed."""
        return [r[0] for r in self._x("SELECT secs FROM content WHERE version=? AND secs IS NOT NULL", (version,))]

    # ----- Immich signals -----
    def put_signals(self, aid, sig):
        self._x("INSERT OR REPLACE INTO signals VALUES(?,?,?)", (aid, json.dumps(sig), time.time()))

    def signals_age(self, aid):
        r = self._x("SELECT at FROM signals WHERE id=?", (aid,))
        return time.time() - r[0][0] if r else None

    def signals(self):
        return {r[0]: json.loads(r[1]) for r in self._x("SELECT id, sig FROM signals")}

    # ----- Josh's ratings -----
    def put_label(self, aid, label):
        if label not in LABELS:
            raise ValueError(f"label must be one of {LABELS}")
        self._x("INSERT OR REPLACE INTO labels VALUES(?,?,?)", (aid, label, time.time()))

    def labels(self, with_skips=False):
        """{id: 1 for good, 0 for bad} (and "skip" for skipped ones with with_skips)."""
        out = {}
        for aid, label in self._x("SELECT id, label FROM labels"):
            if label == "skip":
                if with_skips:
                    out[aid] = "skip"
            else:
                out[aid] = int(label == "good")
        return out

    # ----- the badge's feedback -----
    def last_event(self, badge):
        """(at, id, since) of this badge's last request, or None."""
        r = self._x("SELECT at, id, since FROM events WHERE badge=? ORDER BY n DESC LIMIT 1", (badge,))
        return r[0] if r else None

    def event(self, badge, kind, why, aid, from_id, now=None):
        """One badge request: kind is next, prev, current or report; why is the badge's reason (timer, b, a,
        boot, reset, ...) or None from a badge that doesn't send one; aid is the photo served, from_id the one it
        replaces (for a report, the one reported). dt is how long from_id had been up (since it was first served,
        so a reset's dir=current in between doesn't restart the clock)."""
        now = now or time.time()
        with self.lock:
            last = self.last_event(badge)
            dt = None
            if last and from_id:
                dt = now - (last[2] if last[1] == from_id and last[2] else last[0])
            since = last[2] if last and last[1] == aid and last[2] else now
            self._x("INSERT INTO events(at,badge,kind,why,id,from_id,dt,since) VALUES(?,?,?,?,?,?,?,?)",
                    (now, badge, kind, why, aid, from_id, dt, since))

    def feedback(self, blocked_by_badge=()):
        """Per photo: {"shown", "quick_skips", "returns", "reported"} from the events, plus the photos reported
        before events were kept (`blocked_by_badge`: ids photos.db blocked with reason "badge").

        * A **quick skip**: "next" by a person (why "b", or no why and within QUICK_SKIP_S, since a timer wake
          comes an hour later) within QUICK_SKIP_S of the photo being served. The skipped photo is from_id.
        * A **return**: "prev" (why "a" or none) back to a photo: that photo was wanted again.
        * **Reported**: BOOT."""
        out = {}

        def get(aid):
            return out.setdefault(aid, {"shown": 0, "quick_skips": 0, "returns": 0, "reported": 0})

        for kind, why, aid, from_id, dt in self._x("SELECT kind, why, id, from_id, dt FROM events ORDER BY n"):
            if kind == "report":
                if from_id:
                    get(from_id)["reported"] = 1
                if aid:
                    get(aid)["shown"] += 1
                continue
            if aid and aid != from_id:
                get(aid)["shown"] += 1
            if kind == "next" and from_id and aid != from_id and dt is not None and dt <= QUICK_SKIP_S \
                    and why in (None, "b"):
                get(from_id)["quick_skips"] += 1
            if kind == "prev" and aid and aid != from_id and why in (None, "a"):
                get(aid)["returns"] += 1
        for aid in blocked_by_badge:
            get(aid)["reported"] = 1
        return out

    def counts(self, version, content_version=None):
        q = lambda sql, *a: self._x(sql, a)[0][0]
        return {"scored": q("SELECT count(*) FROM features WHERE version=?", version),
                "described": q("SELECT count(*) FROM content WHERE version=?", content_version),
                "rated": q("SELECT count(*) FROM labels WHERE label<>'skip'"),
                "events": q("SELECT count(*) FROM events")}

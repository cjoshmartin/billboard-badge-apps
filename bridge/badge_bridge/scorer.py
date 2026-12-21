"""`python -m badge_bridge score`: measure the cleared photos that have no e-paper features for this version yet,
and refresh their Immich signals (favourite, stars, albums, named people) every few days.

The server's Scorer thread runs it as a niced subprocess, like the background check, so `/frame` never waits on
it. It only reads from Immich. One run at a time (a lock file in the state dir).
"""
import fcntl, time

from . import quality
from .env import core
from .qstore import QualityStore

SIGNALS_MAX_AGE_S = 3 * 86400


def cleared_ids(st, version):
    """(id, thumbhash) of every cleared photo that isn't blocked, newest check first."""
    return st.db.execute("SELECT id, thumbhash FROM checked c WHERE ok=1 AND version=? AND NOT EXISTS "
                         "(SELECT 1 FROM blocked b WHERE b.id=c.id) ORDER BY checked_at DESC", (version,)).fetchall()


def immich_signals(asset, faces, albums):
    """What Immich says about a photo that might mean Josh likes it. albums is None when the key can't read
    albums (it needs album.read)."""
    rating = (asset.get("exifInfo") or {}).get("rating")
    named = {(f.get("person") or {}).get("id") for f in faces if (f.get("person") or {}).get("name")}
    named |= {p.get("id") for p in asset.get("people") or [] if p.get("name") and not p.get("isHidden")}
    named.discard(None)
    return {"favorite": bool(asset.get("isFavorite")),
            "rating": rating if isinstance(rating, int) else None,
            "albums": None if albums is None else len(albums),
            "named": len(named)}


class Scorer:
    def __init__(self, cfg, im, qs=None, st=None, log=print):
        self.cfg, self.im, self.log = cfg, im, log
        self.st = st or core.Store()
        self.qs = qs or QualityStore()
        self.version = core.check_version(cfg)
        self.qversion = quality.version(cfg)
        self.albums_ok = True

    def albums(self, aid):
        if not self.albums_ok:
            return None
        try:
            return self.im.call("GET", f"/albums?assetId={aid}")
        except core.ImmichError as e:
            if e.status in (401, 403):
                self.albums_ok = False          # the key has no album.read: albums stay unknown
                self.log("albums: the API key can't read albums (album.read), so albums aren't used")
                return None
            if e.status is None:
                raise                           # Immich is down: the run stops
            return None                         # anything else: unknown for this photo

    def one(self, aid, thumbhash, features_needed, signals_needed):
        """Measure one photo. False if Immich says it's gone or changed since it was cleared."""
        try:
            asset = self.im.asset(aid)
        except core.ImmichError as e:
            if e.status in (400, 404):
                return False
            raise
        if asset.get("thumbhash") != thumbhash:
            return False                        # edited since it was cleared: the frame won't serve it either
        faces = self.im.faces(aid)
        if signals_needed:
            self.qs.put_signals(aid, immich_signals(asset, faces, self.albums(aid)))
        if features_needed:
            feats = quality.analyse(self.im.preview(aid), faces, self.cfg)
            self.qs.put_features(aid, self.qversion, thumbhash, feats)
        return True

    def run(self, limit=None):
        todo = []
        rows = cleared_ids(self.st, self.version)
        for aid, th in rows:
            need_f = not self.qs.has_features(aid, self.qversion, th)
            age = self.qs.signals_age(aid)
            need_s = age is None or age > SIGNALS_MAX_AGE_S
            if need_f or need_s:
                todo.append((aid, th, need_f, need_s))
        todo.sort(key=lambda t: not t[2])       # photos with no features first
        if limit is not None:
            todo = todo[:limit]
        t0, done, gone, failed = time.time(), 0, 0, 0
        for i, (aid, th, need_f, need_s) in enumerate(todo, 1):
            try:
                ok = self.one(aid, th, need_f, need_s)
            except core.ImmichError as e:
                if e.status is None:
                    self.log(f"Immich can't be reached, stopping: {e}")
                    break
                failed += 1
                continue
            except (OSError, ValueError) as e:  # a JPEG Pillow can't read, and the like
                failed += 1
                self.log(f"couldn't measure a photo: {type(e).__name__}: {e}")
                continue
            done += ok
            gone += not ok
            if i % 50 == 0:
                self.log(f"{i} of {len(todo)} done ({time.time() - t0:.0f} s)")
        scored = sum(1 for aid, th in rows if self.qs.has_features(aid, self.qversion, th))
        self.log(f"measured {done} photos ({gone} changed or gone, {failed} failed) in {time.time() - t0:.0f} s; "
                 f"{scored} of {len(rows)} cleared photos scored")
        return 0 if not failed else 1


def run(cfg, limit=None, log=print):
    """The command: one run at a time."""
    core.STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(core.STATE / "score.lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            log("another scoring run is going; not starting a second")
            return 0
        im = core.Immich(cfg["immich_url"], core.api_key())
        return Scorer(cfg, im, log=log).run(limit)

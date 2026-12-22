"""Which photo a badge gets: photo-screensaver's pool, its re-check just before showing, and a per-badge history.

`check()` is saver.py's `Feed.check()`, line for line: a photo is served only if its thumbhash is unchanged since
it was cleared, Immich's rules still allow it (no hidden person, no Screensaver/ tag, ...), it isn't blocked
here, and the words Immich has read in it look harmless.
"""
import json, re, threading
from collections import OrderedDict

from . import content, frame, quality, scoring
from .env import core, who_is_in
from .qstore import QualityStore

ImmichError = core.ImmichError


class NothingToShow(Exception):
    pass


class Photos:
    def __init__(self, cfg, immich_factory=None):
        self.cfg = cfg
        self.lock = threading.RLock()
        self._immich_factory = immich_factory or (lambda: core.Immich(self.cfg["immich_url"], core.api_key()))
        self._st = None
        self._qs = None
        self._cache = OrderedDict()     # rendered frames, in memory only: no photos are kept on disk

    # ----- plumbing -----
    @property
    def st(self):
        if self._st is None:
            self._st = core.Store()
        return self._st

    @property
    def qs(self):
        if self._qs is None:
            self._qs = QualityStore()
        return self._qs

    def book(self):
        """The scores of the cleared photos (Q1), as of now."""
        return scoring.Book(self.qs, self.st.db, quality.version(self.cfg), content.version(self.cfg),
                            self.cfg)

    def immich(self):
        if not self.cfg.get("immich_url"):
            raise ImmichError("immich_url isn't set in the bridge's config.json yet")
        return self._immich_factory()

    @property
    def version(self):
        return core.check_version(self.cfg)

    # ----- the re-check (saver.py, Feed.check) -----
    def check(self, im, aid, thumbhash, people):
        """The photo if it may be shown right now, else None."""
        asset, faces = im.asset(aid), im.faces(aid)
        if asset.get("thumbhash") != thumbhash or core.why_not(asset, faces, self.cfg, people) or self.st.is_blocked(aid) \
                or core.private_text(im.text(aid)):
            return None
        return {"asset": asset, "faces": faces, "people": people}

    def cleared_row(self, aid):
        """(id, thumbhash, people) as recorded when the photo was cleared by the current check, or None."""
        r = self.st.db.execute("SELECT id, thumbhash, people FROM checked WHERE id=? AND ok=1 AND version=?",
                               (aid, self.version)).fetchone()
        return tuple(r) if r else None

    # ----- per-badge history -----
    def _hist_path(self, badge):
        return core.STATE / f"history-{badge}.json"

    def history(self, badge):
        p = self._hist_path(badge)
        try:
            h = json.loads(p.read_text())
            return {"items": list(h["items"]), "pos": int(h["pos"])}
        except (OSError, ValueError, KeyError, TypeError):
            return {"items": [], "pos": -1}

    def _save_history(self, badge, h):
        keep = int(self.cfg.get("history", 50))
        if len(h["items"]) > keep:
            cut = len(h["items"]) - keep
            h["items"], h["pos"] = h["items"][cut:], max(-1, h["pos"] - cut)
        p = self._hist_path(badge)
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(h))
        tmp.replace(p)

    # ----- choosing -----
    def _from_history(self, im, h, i):
        """Re-check history[i]. A photo that's no longer allowed is dropped from the history."""
        row = self.cleared_row(h["items"][i])
        photo = row and self.check(im, *row)
        if photo:
            return photo
        del h["items"][i]
        if h["pos"] >= i:
            h["pos"] -= 1
        return None

    def candidates(self):
        """Pool rows to try, in the pool's weighted order. With selection on (Q1: `min_score` or `keep_top_pct`),
        the photos that pass come first and the rest after, so a re-check that refuses every passing photo still
        leaves something to show; with too few passing (`min_keep`), the pool as it is."""
        sel = scoring.selection(self.cfg)
        rows = self.st.pick(self.version, self.cfg, n=10 ** 6 if sel else 20)
        if sel and rows:
            try:
                combined = {aid: s[1] for aid, s in self.book().scores().items()}
                keep = scoring.passing(self.cfg, combined, [r[0] for r in rows])
            except Exception:                       # never let scoring stop the frame
                keep = None
            if keep is not None:
                good = [r for r in rows if r[0] in keep][:20]
                return good + [r for r in rows[:20] if r[0] not in keep]
        return rows[:20]

    def _pick_new(self, im, current):
        """A new photo from the pool, other than the current one unless it's the only one that may be shown."""
        rows = self.candidates()
        if not rows:
            raise NothingToShow("no cleared photos yet")
        for aid, thumbhash, people in rows:
            if aid == current:
                continue
            photo = self.check(im, aid, thumbhash, people)
            if photo:
                return photo
        row = current and self.cleared_row(current)
        photo = row and self.check(im, *row)
        if photo:
            return photo
        raise NothingToShow("none of the photos picked passed the re-check")

    def choose(self, badge, direction, why=None, record=False, reported=None):
        """The photo to show for next, prev or current, re-checked with Immich just now. With record=True it's a
        badge's request, kept as feedback (Q1): `why` is the badge's reason, `reported` the photo a report was for."""
        with self.lock:
            im = self.immich()
            try:
                self.st.send_pending(im)
            except ImmichError:
                pass                                    # tried again next time
            h = self.history(badge)
            asked = direction
            before = h["items"][h["pos"]] if 0 <= h["pos"] < len(h["items"]) else None
            photo = None
            if direction == "prev":
                while photo is None and h["pos"] > 0:
                    photo = self._from_history(im, h, h["pos"] - 1)
                    if photo:
                        h["pos"] -= 1
                if photo is None:
                    direction = "current"               # nothing older: stay put
            if direction == "current":
                if 0 <= h["pos"] < len(h["items"]):
                    photo = self._from_history(im, h, h["pos"])
                if photo is None:
                    direction = "next"                  # never leave a barred photo up: move on
            if direction == "next":
                while photo is None and h["pos"] + 1 < len(h["items"]):
                    photo = self._from_history(im, h, h["pos"] + 1)
                    if photo:
                        h["pos"] += 1
                if photo is None:
                    current = h["items"][h["pos"]] if 0 <= h["pos"] < len(h["items"]) else None
                    photo = self._pick_new(im, current)
                    if photo["asset"]["id"] != current:
                        h["items"] = h["items"][:h["pos"] + 1] + [photo["asset"]["id"]]
                        h["pos"] = len(h["items"]) - 1
                    self.st.shown(photo["asset"]["id"])
            self._save_history(badge, h)
            if record:
                try:
                    self.qs.event(badge, "report" if reported else asked, why, photo["asset"]["id"],
                                  reported or before)
                except Exception:                       # feedback is nice to have; the frame isn't
                    pass
            return photo

    def preview_photo(self, aid):
        """A cleared photo by id, re-checked like any other. None if it may not be shown."""
        with self.lock:
            row = self.cleared_row(aid)
            if not row:
                return None
            return self.check(self.immich(), *row)

    # ----- reporting -----
    def report(self, badge, aid):
        """Tag the photo Screensaver/Badge in Immich and block it here. If Immich can't be reached, the tag is
        queued and sent later, as the PC does; it's blocked here either way."""
        if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", aid or ""):
            raise ValueError("bad photo id")
        with self.lock:
            self.st.block(aid, "badge")                 # blocked here first, whatever happens next
            h = self.history(badge)
            if aid in h["items"]:
                i = h["items"].index(aid)
                del h["items"][i]
                if h["pos"] >= i:
                    h["pos"] -= 1
                self._save_history(badge, h)
            for key in [k for k in self._cache if k[0] == aid]:
                del self._cache[key]
            try:
                im = self.immich()
                self.st.send_pending(im)
                im.add_tag(aid, "badge")
                return True
            except ImmichError:
                self.st.queue("add_tag", aid, "badge")
                return False

    # ----- frames -----
    def frame(self, photo, panel, red=None):
        """The rendered frame for a re-checked photo. Kept in memory for a few photos, keyed on everything that
        shapes it, so prev/next between recent photos is quick."""
        a, faces = photo["asset"], photo["faces"]
        red = self.cfg.get("red", 0.5) if red is None else red
        gray = int(self.cfg.get("gray_level", 150))
        style = self.cfg.get("style", "guide")
        label = who_is_in(faces) if self.cfg.get("show_names", True) and any(
            (f.get("person") or {}).get("name") for f in faces) else ""
        shape = tuple(sorted((f.get("boundingBoxX1"), f.get("boundingBoxY1"), f.get("boundingBoxX2"),
                              f.get("boundingBoxY2")) for f in faces))
        key = (a["id"], a.get("thumbhash"), panel, red, gray, label, shape, style)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        jpeg = self.immich().preview(a["id"])
        fr = frame.render(jpeg, faces, panel, red, gray, label, style)
        self._cache[key] = fr
        while len(self._cache) > 8:
            self._cache.popitem(last=False)
        return fr

    # ----- status -----
    def status(self):
        st = self.st
        return {"cleared": st.cleared(self.version),
                "pool_target": self.cfg["pool_target"],
                "queued_labels": st.db.execute("SELECT count(*) FROM pending").fetchone()[0]}

    def quality_status(self):
        """Counts only (it's on /health): photos scored, rated, and what selection does now."""
        book = self.book()
        c = self.qs.counts(book.version, book.content_version)
        sel = scoring.selection(self.cfg)
        out = {"scored": c["scored"], "described": c["described"], "rated": c["rated"],
               "model": scoring.load_model()["kind"],
               "selection": "off" if sel is None else f"{sel[0]} {sel[1]:g}"}
        if sel:
            pool = [r[0] for r in st_ids(self.st, self.version)]
            keep = scoring.passing(self.cfg, {a: s[1] for a, s in book.scores().items()}, pool)
            out["passing"] = None if keep is None else len(keep)
            if keep is None:
                out["selection"] += f" (fewer than {self.cfg.get('min_keep', scoring.MIN_KEEP)} pass: ignored)"
        return out


def st_ids(st, version):
    return st.db.execute("SELECT id FROM checked c WHERE ok=1 AND version=? AND NOT EXISTS "
                         "(SELECT 1 FROM blocked b WHERE b.id=c.id)", (version,)).fetchall()

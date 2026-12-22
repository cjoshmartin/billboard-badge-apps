"""Q1: one 0-100 score per photo from the e-paper features, Immich's signals and the badge's feedback; which
photos the frame may pick from; and `calibrate`, which fits the weights to Josh's ratings.

A model is a logistic one: score = 100 * sigmoid(b + sum(w * (x - mu) / sd)). Two are kept:

* `epaper`: the e-paper features only (quality.py), the "does it look good on the panel" score;
* `combined`: those plus favourite, stars, albums, named people, the badge's quick skips, returns and
  reports, and (Q2) what the vision model says is in the photo (content.py). This is the one selection uses.

Until `calibrate` has enough ratings, the defaults below are used: hand-set weights, and mu/sd anchors read off
the first scoring of the cleared photos (so a default score means the same thing whatever photos are cleared).
"""
import json, math, random, time

from . import content
from .env import core

# name: (weight, mu, sd). The e-paper anchors are about the median and spread of the 1001 cleared photos on
# 2026-12-21, so 50 is a typical photo. Each term is clipped to +-3 sd, so one odd feature can't decide alone.
DEFAULT_EPAPER = {
    "ink_sd":    (1.2, 0.225, 0.047),   # the frame goes from light to dark: not dull
    "mid_gray":  (-0.7, 0.47, 0.18),    # flat mid-gray dither, Josh's main complaint
    "texture":   (-0.3, 0.85, 0.15),    # fine dither of any density
    "dark":      (-0.8, 0.0, 0.10),     # mostly solid black
    "spread":    (0.3, 0.85, 0.11),     # tones that fill the range
    "sharpness": (0.4, 2.4, 0.47),      # crisp photos stay crisp
    "structure": (0.2, 0.993, 0.01),    # shapes survive the dither (only the worst few differ)
    "face_kept": (0.5, 1.0, 0.05),      # faces not cut by the crop
    "face_area": (0.2, 0.03, 0.10),     # a face big enough to see
    "red_solid": (0.1, 0.0, 0.03),      # some usable red
}
DEFAULT_SIGNALS = {
    "favorite":    (1.2, 0, 1),
    "stars":       (0.4, 0, 1),         # Immich's 1-5 stars (0 unrated)
    "rejected":    (-3.0, 0, 1),        # rated -1 in Immich
    "album":       (0.4, 0, 1),         # in at least one album (needs album.read on the key)
    "named":       (0.3, 0, 1),         # named people in it, up to 3
    "quick_skips": (-0.6, 0, 1),        # up to 3
    "returns":     (0.6, 0, 1),         # up to 3
    "reported":    (-4.0, 0, 1),
}
EPAPER = tuple(DEFAULT_EPAPER)
SIGNALS = tuple(DEFAULT_SIGNALS)
CHECK = ("pets",)                       # Q2: the check's own answers in photos.db (content.check_pets)
# Q2: the vision model's answers (content.py). The subject one-hots are measured but not weighed: on Josh's
# ratings they added nothing in cross-validation (is_person and is_object a little, the rest none).
CONTENT = tuple(k for k in content.FEATURES if k not in content.SUBJECT_FEATURES)
ALL = EPAPER + SIGNALS + CHECK + CONTENT   # CHECK and CONTENT have no default weights; only a fit gives them any
L2 = 10.0                               # the fit's regularisation (see fit_logistic): picked by cross-validation
FIT_MIN = 30                            # ratings needed before calibrate fits weights,
FIT_MIN_EACH = 8                        # with at least this many good and this many bad
MIN_KEEP = 50                           # selection falls back to every cleared photo below this many passing


def default_model():
    return {"kind": "default", "at": None, "n": 0,
            "epaper": {"b": 0.0, "terms": {k: list(v) for k, v in DEFAULT_EPAPER.items()}},
            "combined": {"b": 0.0, "terms": {k: list(v) for k, v in {**DEFAULT_EPAPER, **DEFAULT_SIGNALS}.items()}}}


def model_path():
    return core.STATE / "quality_model.json"


def load_model():
    try:
        m = json.loads(model_path().read_text())
        if m.get("epaper") and m.get("combined"):
            return m
    except (OSError, ValueError):
        pass
    return default_model()


def save_model(m):
    p = model_path()
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(m, indent=1) + "\n")
    tmp.replace(p)


# ----- rows and scores ---------------------------------------------------------------------------------------
def signal_values(sig, fb):
    """The signal features from Immich's record (`sig`, from the scorer) and the badge's feedback (`fb`)."""
    sig, fb = sig or {}, fb or {}
    rating = sig.get("rating") or 0
    return {"favorite": int(bool(sig.get("favorite"))),
            "stars": max(0, min(5, rating)),
            "rejected": int(rating == -1),
            "album": int(bool(sig.get("albums"))),
            "named": min(3, sig.get("named") or 0),
            "quick_skips": min(3, fb.get("quick_skips", 0)),
            "returns": min(3, fb.get("returns", 0)),
            "reported": int(bool(fb.get("reported")))}


def content_values(answer):
    """The content features from the vision model's raw answer, all None when there's none yet."""
    return content.features(content.parse(answer)) if answer is not None else dict.fromkeys(CONTENT)


def rows(feats, signals, feedback, answers=None, pets=None):
    """{id: {feature: value}} for every photo with e-paper features."""
    answers, pets = answers or {}, pets or {}
    return {aid: {**f, **signal_values(signals.get(aid), feedback.get(aid)),
                  "pets": None if pets.get(aid) is None else min(3, pets[aid]),
                  **content_values(answers.get(aid))}
            for aid, f in feats.items()}


def sigmoid(z):
    return 1 / (1 + math.exp(-max(-40.0, min(40.0, z))))


CLIP = 3.0


def z(v, mu, sd):
    """A standardised feature, clipped to +-CLIP. A missing one (None: the vision model hasn't been asked about
    the photo yet, or couldn't say) counts as typical: 0."""
    if v is None:
        return 0.0
    return max(-CLIP, min(CLIP, (v - mu) / (sd or 1)))


def logit(part, x):
    return part["b"] + sum(w * z(x.get(k), mu, sd) for k, (w, mu, sd) in part["terms"].items())


def score(part, x):
    return round(100 * sigmoid(logit(part, x)), 1)


def scores(model, table):
    """{id: (epaper, combined)} for a rows() table."""
    return {aid: (score(model["epaper"], x), score(model["combined"], x)) for aid, x in table.items()}


class Book:
    """Everything needed to score the cleared photos now: read from quality.db and photos.db on each call
    (about 1000 rows, a few ms)."""

    def __init__(self, qstore, photos_db, version, content_version=None, cfg=None):
        self.q, self.pdb, self.version, self.content_version = qstore, photos_db, version, content_version
        self.cfg = cfg

    def blocked_by_badge(self):
        return [r[0] for r in self.pdb.execute("SELECT id FROM blocked WHERE reason='badge'")]

    def table(self):
        answers = self.q.content(self.content_version) if self.content_version else {}
        pets = content.check_pets(self.pdb, self.cfg) if self.cfg else {}
        return rows(self.q.features(self.version), self.q.signals(), self.q.feedback(self.blocked_by_badge()), answers,
                    pets)

    def scores(self, model=None):
        return scores(model or load_model(), self.table())


# ----- selection ---------------------------------------------------------------------------------------------
def selection(cfg):
    """("min_score", n), ("keep_top_pct", p) or None when selection is off (the default)."""
    if cfg.get("min_score") is not None:
        return "min_score", float(cfg["min_score"])
    if cfg.get("keep_top_pct") is not None:
        return "keep_top_pct", float(cfg["keep_top_pct"])
    return None


def passing(cfg, combined, pool):
    """The ids in `pool` (cleared photos) that pass the cut-off, by combined score, or None when selection is
    off or fewer than `min_keep` pass (so the frame never runs dry). Unscored photos don't pass."""
    sel = selection(cfg)
    if sel is None:
        return None
    scored = {aid: combined[aid] for aid in pool if aid in combined}
    if sel[0] == "min_score":
        keep = {aid for aid, s in scored.items() if s >= sel[1]}
    else:
        ranked = sorted(scored, key=scored.get, reverse=True)
        keep = set(ranked[:int(round(len(ranked) * max(0.0, min(100.0, sel[1])) / 100))])
    if len(keep) < int(cfg.get("min_keep", MIN_KEEP)):
        return None
    return keep


# ----- calibration -------------------------------------------------------------------------------------------
def auc(values, labels):
    """The chance a random good photo has a higher value than a random bad one (ties count half). None
    without both kinds."""
    pos = [v for v, y in zip(values, labels) if y == 1]
    neg = [v for v, y in zip(values, labels) if y == 0]
    if not pos or not neg:
        return None
    ranked = sorted((v, i) for i, v in enumerate(values))
    rank = [0.0] * len(values)
    i = 0
    while i < len(ranked):
        j = i
        while j + 1 < len(ranked) and ranked[j + 1][0] == ranked[i][0]:
            j += 1
        for k in range(i, j + 1):
            rank[ranked[k][1]] = (i + j) / 2 + 1
        i = j + 1
    rpos = sum(r for r, y in zip(rank, labels) if y == 1)
    return (rpos - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg))


def fit_logistic(X, y, l2=None, iters=50, tol=1e-8):
    """L2-regularised logistic regression on already standardised X, by Newton's method (a few dozen features and
    about a thousand ratings: a handful of steps, in pure Python). Minimises the log loss plus l2/2 * |w|^2 (the
    intercept isn't penalised). Returns (b, w)."""
    l2 = L2 if l2 is None else l2
    n, d = len(X), len(X[0]) if X else 0
    rows_ = [[1.0] + list(xi) for xi in X]
    beta = [0.0] * (d + 1)
    for _ in range(iters):
        g = [0.0] + [l2 * v for v in beta[1:]]
        H = [[0.0] * (d + 1) for _ in range(d + 1)]
        for j in range(1, d + 1):
            H[j][j] = l2
        for r, yi in zip(rows_, y):
            p = sigmoid(sum(a * c for a, c in zip(beta, r)))
            e, s = p - yi, max(p * (1 - p), 1e-9)
            for j, rj in enumerate(r):
                if rj:
                    g[j] += e * rj
                    sr = s * rj
                    Hj = H[j]
                    for k in range(j, d + 1):
                        Hj[k] += sr * r[k]
        for j in range(d + 1):
            for k in range(j):
                H[j][k] = H[k][j]
        step = solve(H, g)
        beta = [b_ - s_ for b_, s_ in zip(beta, step)]
        if max((abs(s_) for s_ in step), default=0) < tol:
            break
    return beta[0], beta[1:]


def solve(A, b):
    """A x = b by Gaussian elimination with partial pivoting (A is small and positive definite here)."""
    n = len(b)
    M = [list(row) + [v] for row, v in zip(A, b)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[p] = M[p], M[c]
        piv = M[c][c] or 1e-12
        for r in range(c + 1, n):
            f = M[r][c] / piv
            if f:
                Mr, Mc = M[r], M[c]
                for k in range(c, n + 1):
                    Mr[k] -= f * Mc[k]
    x = [0.0] * n
    for c in range(n - 1, -1, -1):
        x[c] = (M[c][n] - sum(M[c][k] * x[k] for k in range(c + 1, n))) / (M[c][c] or 1e-12)
    return x


def fit_part(names, table, labels, pool_stats):
    """A model part fitted on the rated photos: features standardised by the pool's mean and sd; features that
    don't vary among the rated photos are left out."""
    ids = [aid for aid in labels if aid in table]
    use = [k for k in names if len({table[aid].get(k) or 0 for aid in ids}) > 1 and pool_stats[k][1] > 0]
    X = [[z(table[aid].get(k), *pool_stats[k]) for k in use] for aid in ids]
    y = [labels[aid] for aid in ids]
    b, w = fit_logistic(X, y)
    return {"b": round(b, 4), "terms": {k: [round(wk, 4), pool_stats[k][0], pool_stats[k][1]] for k, wk in zip(use, w)}}


def pool_stats(table, names):
    out = {}
    for k in names:
        v = [x[k] for x in table.values() if x.get(k) is not None]
        mu = sum(v) / len(v) if v else 0.0
        sd = math.sqrt(sum((a - mu) ** 2 for a in v) / len(v)) if v else 0.0
        out[k] = (round(mu, 5), round(sd, 5))
    return out


def cross_val_auc(names, table, labels, stats, k=5, seed=1):
    """k-fold cross-validated AUC of fitting `names` (how well a fit does on ratings it didn't see)."""
    ids = [aid for aid in labels if aid in table]
    random.Random(seed).shuffle(ids)
    preds, ys = [], []
    for f in range(k):
        test = ids[f::k]
        train = {aid: labels[aid] for aid in ids if aid not in set(test)}
        if len(set(train.values())) < 2 or not test:
            continue
        part = fit_part(names, table, train, stats)
        preds += [logit(part, table[aid]) for aid in test]
        ys += [labels[aid] for aid in test]
    return auc(preds, ys)


def enough(labels):
    good = sum(labels.values())
    return len(labels) >= FIT_MIN and good >= FIT_MIN_EACH and len(labels) - good >= FIT_MIN_EACH


def calibrate(table, labels, model=None, fit=True):
    """Report how each signal and the scores agree with the ratings, and (with enough ratings and fit=True) a
    fitted model. Returns (model to use, report lines)."""
    labels = {aid: y for aid, y in labels.items() if aid in table}
    model = model or default_model()
    out = []
    good = sum(labels.values())
    out.append(f"Ratings: {len(labels)} ({good} good, {len(labels) - good} bad), photos scored: {len(table)}")
    stats = pool_stats(table, ALL)
    fitted = False
    if fit and enough(labels):
        model = {"kind": "fitted", "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "n": len(labels),
                 "epaper": fit_part(EPAPER, table, labels, stats),
                 "combined": fit_part(ALL, table, labels, stats)}
        fitted = True
    elif fit:
        out.append(f"Not enough ratings to fit weights yet (need {FIT_MIN}, with {FIT_MIN_EACH} good and "
                   f"{FIT_MIN_EACH} bad): using the {model['kind']} weights.")
    out.append(f"Weights: {model['kind']}" + (f", fitted on {model['n']} ratings" if model["kind"] == "fitted" else ""))

    ids = list(labels)
    ys = [labels[a] for a in ids]
    out.append("")
    out.append("How each signal agrees with the ratings (AUC: 1 = always ranks good above bad, 0.5 = chance,")
    out.append("below 0.5 = higher means worse):")
    for k in ALL:
        if all(table[i].get(k) is None for i in ids):
            continue                    # not asked yet (Q2)
        a = auc([table[i].get(k) or 0 for i in ids], ys)
        has = sum(1 for i in ids if table[i].get(k))
        out.append(f"  {k:<12} {'  -  ' if a is None else f'{a:5.2f}'}   (non-zero for {has} of {len(ids)} rated)")
    sc = scores(model, {i: table[i] for i in ids})
    out.append("")
    for which, j in (("e-paper score", 0), ("combined score", 1)):
        vals = [sc[i][j] for i in ids]
        a = auc(vals, ys)
        acc = sum((v >= 50) == bool(y) for v, y in zip(vals, ys)) / len(ys) if ys else None
        out.append(f"{which:<15} AUC {'-' if a is None else f'{a:.2f}'}, agreement at 50: "
                   f"{'-' if acc is None else f'{100 * acc:.0f}%'}")
    if fitted:
        described = sum(1 for i in ids if table[i].get("frame") is not None)
        out.append(f"Vision model answers (Q2) for {described} of {len(ids)} rated photos")
        for which, names in (("e-paper", EPAPER), ("Q1 (e-paper, Immich, badge)", EPAPER + SIGNALS),
                             ("content (vision model, pets)", CHECK + CONTENT), ("combined", ALL)):
            cv = cross_val_auc(names, table, labels, stats)
            out.append(f"{which} fit, 5-fold cross-validated AUC: {'-' if cv is None else f'{cv:.2f}'}")
    out.append("")
    out += cutoff_table(scores(model, table), labels)
    return model, out


def cutoff_table(sc, labels, cuts=(0, 10, 20, 30, 40, 50, 60, 70, 80, 90)):
    """For each min_score: what share of the scored photos it keeps, and how it agrees with the ratings."""
    combined = {aid: s[1] for aid, s in sc.items()}
    n = len(combined) or 1
    ranked = sorted(combined.values(), reverse=True)
    out = ["Cut-offs (combined score; keep_top_pct is the same cut by share):",
           "  min_score  keeps  keep%  good kept  bad dropped  agreement"]
    rated = [(combined[a], y) for a, y in labels.items() if a in combined]
    g = sum(y for _, y in rated)
    b = len(rated) - g
    for c in cuts:
        kept = sum(1 for v in ranked if v >= c)
        gk = sum(1 for v, y in rated if y and v >= c)
        bd = sum(1 for v, y in rated if not y and v < c)
        agree = (gk + bd) / len(rated) if rated else None
        out.append(f"  {c:>9}  {kept:>5}  {100 * kept / n:4.0f}%  "
                   f"{(f'{gk}/{g}' if rated else '-'):>9}  {(f'{bd}/{b}' if rated else '-'):>11}  "
                   f"{'-' if agree is None else f'{100 * agree:.0f}%':>9}")
    return out


def histogram(values, step=10):
    """Counts per score band: {"0-10": n, "10-20": n, ..., "90-100": n} (each band holds its lower bound)."""
    bands = 100 // step
    out = {f"{lo * step}-{(lo + 1) * step}": 0 for lo in range(bands)}
    for v in values:
        lo = min(int(v // step), bands - 1)
        out[f"{lo * step}-{(lo + 1) * step}"] += 1
    return out

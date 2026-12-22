"""Q1: the score model, selection, calibration, the rating sample and the badge's feedback."""
import random

import pytest

from badge_bridge import rate, scoring
from badge_bridge.env import core
from badge_bridge.qstore import QUICK_SKIP_S, QualityStore


@pytest.fixture
def qs(tmp_path):
    return QualityStore(tmp_path / "quality.db")


def epaper(**kw):
    """A middling photo by the default anchors, with some features changed."""
    x = {k: mu for k, (w, mu, sd) in scoring.DEFAULT_EPAPER.items()}
    x.update(kw)
    return x


# ----- scores ------------------------------------------------------------------------------------------
def test_default_scores_move_the_right_way():
    m = scoring.default_model()
    mid = scoring.score(m["epaper"], epaper())
    assert mid == 50
    dull = epaper(ink_sd=0.1, mid_gray=0.9, texture=0.98)            # a flat gray frame
    crisp = epaper(ink_sd=0.33, mid_gray=0.15, texture=0.5)
    assert scoring.score(m["epaper"], dull) < 10 and scoring.score(m["epaper"], crisp) > 90
    assert scoring.score(m["epaper"], epaper(dark=0.5)) < 25                # mostly black
    assert scoring.score(m["epaper"], epaper(face_kept=0.5)) < mid < scoring.score(m["epaper"], epaper(sharpness=3.2))
    assert scoring.score(m["epaper"], epaper(spread=0.4)) < mid
    x = {**epaper(), **scoring.signal_values({"favorite": True}, None)}
    assert scoring.score(m["combined"], x) > scoring.score(m["combined"], epaper())
    x = {**epaper(), **scoring.signal_values(None, {"reported": 1})}
    assert scoring.score(m["combined"], x) < 5


def test_one_odd_feature_cant_decide_alone():
    m = scoring.default_model()
    assert scoring.z(10, 0, 1) == scoring.CLIP and scoring.z(None, 1, 1) == 0     # missing: typical
    assert scoring.score(m["epaper"], epaper(structure=0.5)) == scoring.score(m["epaper"], epaper(structure=0.96))


def test_signal_values():
    v = scoring.signal_values({"favorite": True, "rating": 4, "albums": 2, "named": 7},
                              {"quick_skips": 5, "returns": 1, "reported": 0})
    assert v == {"favorite": 1, "stars": 4, "rejected": 0, "album": 1, "named": 3, "quick_skips": 3,
                 "returns": 1, "reported": 0}
    assert scoring.signal_values({"rating": -1, "albums": None}, None)["rejected"] == 1
    assert scoring.signal_values(None, None) == dict.fromkeys(scoring.SIGNALS, 0)


def test_model_saved_and_loaded(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "STATE", tmp_path)
    assert scoring.load_model()["kind"] == "default"
    m = scoring.default_model()
    m["kind"] = "fitted"
    scoring.save_model(m)
    assert scoring.load_model()["kind"] == "fitted"
    (tmp_path / "quality_model.json").write_text("{broken")
    assert scoring.load_model()["kind"] == "default"


def test_histogram():
    h = scoring.histogram([0, 9.9, 10, 55, 99.9, 100])
    assert h["0-10"] == 2 and h["10-20"] == 1 and h["50-60"] == 1 and h["90-100"] == 2 and sum(h.values()) == 6


# ----- selection ---------------------------------------------------------------------------------------
def test_selection_is_off_by_default():
    cfg = {"min_score": None, "keep_top_pct": None}
    assert scoring.selection(cfg) is None
    assert scoring.passing(cfg, {"a": 90}, ["a"]) is None


def test_passing_min_score_and_top_pct():
    combined = {f"p{i}": float(i) for i in range(100)}
    pool = list(combined) + ["unscored"]
    keep = scoring.passing({"min_score": 60, "min_keep": 10}, combined, pool)
    assert keep == {f"p{i}" for i in range(60, 100)}
    keep = scoring.passing({"keep_top_pct": 25, "min_keep": 10}, combined, pool)
    assert keep == {f"p{i}" for i in range(75, 100)}
    assert scoring.passing({"min_score": 60, "keep_top_pct": 5, "min_keep": 10}, combined, pool) == \
        {f"p{i}" for i in range(60, 100)}                      # min_score wins


def test_passing_falls_back_when_too_few_pass():
    combined = {f"p{i}": float(i) for i in range(100)}
    assert scoring.passing({"min_score": 95, "min_keep": 50}, combined, list(combined)) is None
    assert len(scoring.passing({"min_score": 95, "min_keep": 5}, combined, list(combined))) == 5
    assert scoring.passing({"min_score": 0, "min_keep": 50}, combined, ["p1", "p2"]) is None    # small pool


# ----- calibration -------------------------------------------------------------------------------------
def test_auc():
    assert scoring.auc([1, 2, 3, 4], [0, 0, 1, 1]) == 1
    assert scoring.auc([4, 3, 2, 1], [0, 0, 1, 1]) == 0
    assert scoring.auc([1, 1, 1, 1], [0, 1, 0, 1]) == 0.5
    assert scoring.auc([1, 2], [1, 1]) is None


def test_fit_logistic_finds_the_direction():
    rnd = random.Random(3)
    X = [[rnd.gauss(0, 1), rnd.gauss(0, 1)] for _ in range(200)]
    y = [int(x[0] - 0.2 * x[1] + rnd.gauss(0, 0.3) > 0) for x in X]
    b, w = scoring.fit_logistic(X, y)
    assert w[0] > 1.0 and w[1] < 0 and abs(b) < 0.5


def synthetic(n=120, seed=4):
    """A pool where Josh likes photos with little texture and his favourites."""
    rnd = random.Random(seed)
    table, labels = {}, {}
    for i in range(n):
        x = epaper(texture=rnd.uniform(0.1, 0.9), spread=rnd.uniform(0.5, 1), sharpness=rnd.uniform(1, 3),
                   ink_sd=rnd.uniform(0.1, 0.35))
        x.update(scoring.signal_values({"favorite": rnd.random() < 0.2}, None))
        table[f"p{i}"] = x
        if i < 80:
            labels[f"p{i}"] = int(x["texture"] < 0.5 or x["favorite"])
    return table, labels


def test_calibrate_fits_and_reports():
    table, labels = synthetic()
    model, lines = scoring.calibrate(table, labels, scoring.default_model())
    text = "\n".join(lines)
    assert model["kind"] == "fitted" and model["n"] == 80
    assert model["combined"]["terms"]["texture"][0] < 0 and model["combined"]["terms"]["favorite"][0] > 0
    assert "Ratings: 80" in text and "cross-validated AUC" in text and "min_score" in text
    tex = next(l for l in lines if l.strip().startswith("texture"))
    assert float(tex.split()[1]) < 0.2                          # higher texture, worse: far below 0.5
    comb = next(l for l in lines if l.startswith("combined score"))
    assert float(comb.split("AUC ")[1].split(",")[0]) > 0.9
    sc = scoring.scores(model, table)
    assert scoring.auc([sc[a][1] for a in labels], list(labels.values())) > 0.9


def test_calibrate_with_too_few_ratings_keeps_the_weights():
    table, labels = synthetic()
    few = dict(list(labels.items())[:10])
    model, lines = scoring.calibrate(table, few, scoring.default_model())
    assert model["kind"] == "default" and any("Not enough ratings" in l for l in lines)
    model, lines = scoring.calibrate(table, {}, scoring.default_model())
    assert model["kind"] == "default" and any(l.strip().startswith("0") for l in lines)    # the table still prints


def test_cutoff_table():
    sc = {"a": (0, 10), "b": (0, 55), "c": (0, 80), "d": (0, 95)}
    lines = scoring.cutoff_table(sc, {"a": 0, "b": 0, "c": 1, "d": 1}, cuts=(0, 50, 60))
    row = {int(l.split()[0]): l.split() for l in lines[2:]}
    assert row[0][1:3] == ["4", "100%"] and row[60][1:3] == ["2", "50%"]
    assert row[60][3:] == ["2/2", "2/2", "100%"] and row[50][3:] == ["2/2", "1/2", "75%"]


# ----- the rating sample -------------------------------------------------------------------------------
def test_sample_covers_every_band():
    scores = {f"p{i}": i / 10 for i in range(1000)}                 # most photos near... anywhere: bands are equal
    seen, rnd = [], random.Random(5)
    for _ in range(40):
        seen.append(rate.sample(scores, seen, rng=rnd))
    bands = rate.bands(scores)
    per = [sum(1 for a in seen if bands[a] == b) for b in range(rate.BANDS)]
    assert per == [4] * rate.BANDS and len(set(seen)) == 40


def test_sample_skips_seen_and_excluded_and_ends():
    scores = {"a": 1, "b": 2, "c": 3}
    assert rate.sample(scores, ["a", "b"], ["c"]) is None
    assert rate.sample(scores, ["a"], ["b"]) == "c"
    assert rate.sample({}, []) is None


def test_rating_key_and_cookie():
    cfg = {"rating_key": "k3y"}
    assert rate.key_ok(cfg, "k3y") and not rate.key_ok(cfg, "nope") and not rate.key_ok(cfg, None)
    assert not rate.key_ok({}, "")
    assert rate.cookie_key("a=1; badge_rate=k3y; b=2") == "k3y" and rate.cookie_key(None) is None
    assert "HttpOnly" in rate.set_cookie("k3y") and "SameSite=Strict" in rate.set_cookie("k3y")


# ----- the badge's feedback ----------------------------------------------------------------------------
def test_quick_skip_by_b(qs):
    qs.event("pf", "next", "timer", "x", None, now=1000)
    qs.event("pf", "next", "b", "y", "x", now=1060)                 # B a minute after x came up
    qs.event("pf", "next", "timer", "z", "y", now=1060 + 3600)      # the hourly wake: not a skip
    fb = qs.feedback()
    assert fb["x"]["quick_skips"] == 1 and fb["y"]["quick_skips"] == 0 and fb["z"]["shown"] == 1


def test_quick_skip_without_why_by_timing(qs):
    """An older badge sends no why: a next within QUICK_SKIP_S is a person, an hour later the timer."""
    qs.event("pf", "next", None, "x", None, now=1000)
    qs.event("pf", "next", None, "y", "x", now=1000 + QUICK_SKIP_S - 1)
    qs.event("pf", "next", None, "z", "y", now=1000 + QUICK_SKIP_S - 1 + 3600)
    fb = qs.feedback()
    assert fb["x"]["quick_skips"] == 1 and fb["y"]["quick_skips"] == 0


def test_a_reset_in_between_doesnt_restart_the_clock(qs):
    qs.event("pf", "next", "timer", "x", None, now=1000)
    qs.event("pf", "current", "reset", "x", "x", now=1000 + 3000)   # same photo again
    qs.event("pf", "next", "b", "y", "x", now=1000 + 3060)          # x had been up 51 minutes
    assert qs.feedback()["x"]["quick_skips"] == 0
    assert qs.db.execute("SELECT dt FROM events ORDER BY n DESC LIMIT 1").fetchone()[0] == 3060


def test_return_and_report(qs):
    qs.event("pf", "next", "b", "x", None, now=1000)
    qs.event("pf", "next", "b", "y", "x", now=1030)
    qs.event("pf", "prev", "a", "x", "y", now=1050)                 # back to x: wanted
    qs.event("pf", "report", "boot", "z", "x", now=1100)            # then reported anyway
    fb = qs.feedback(blocked_by_badge=["old"])
    assert fb["x"]["returns"] == 1 and fb["x"]["reported"] == 1 and fb["x"]["quick_skips"] == 1
    assert fb["old"]["reported"] == 1 and fb["z"]["shown"] == 1


def test_badges_are_separate(qs):
    qs.event("one", "next", "b", "x", None, now=1000)
    qs.event("two", "next", "b", "y", None, now=5000)
    qs.event("one", "next", "b", "z", "x", now=1010)
    assert qs.feedback()["x"]["quick_skips"] == 1


def test_labels(qs):
    qs.put_label("a", "good")
    qs.put_label("b", "bad")
    qs.put_label("c", "skip")
    qs.put_label("b", "good")                                       # rated again: the last one counts
    assert qs.labels() == {"a": 1, "b": 1}
    assert qs.labels(with_skips=True) == {"a": 1, "b": 1, "c": "skip"}
    with pytest.raises(ValueError):
        qs.put_label("a", "meh")

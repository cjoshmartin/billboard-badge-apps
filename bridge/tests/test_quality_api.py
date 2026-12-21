"""Q1 through the HTTP API, against a fake Immich: why=, feedback events, the scorer, selection, /scores and the
rating page."""
import json, urllib.error, urllib.request

import pytest

from badge_bridge import scorer, scoring
from badge_bridge.env import core
from test_api import TOKEN, bridge, immich, photos  # noqa: F401  (fixtures)

KEY = "rate-key"


@pytest.fixture
def b(bridge):
    bridge.app.cfg["rating_key"] = KEY
    return bridge


def get(b, path, cookie=None, token=None, method="GET"):
    req = urllib.request.Request(b.url + path, method=method, data=b"" if method == "POST" else None)
    if cookie:
        req.add_header("Cookie", cookie)
    if token:
        req.add_header("Authorization", f"Bearer {token}")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **kw):
            return None
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=30) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def events(b):
    return b.app.photos.qs.db.execute("SELECT kind, why, id, from_id FROM events ORDER BY n").fetchall()


def timer_next(b):
    """dir=next as the hourly wake asks for it (not a person's skip, which would count against the photo)."""
    code, h, _ = b.call("/frame?dir=next&panel=84&why=timer")
    assert code == 200
    return h["X-Photo-Id"]


def score_all(b):
    s = scorer.Scorer(b.app.cfg, b.app.photos.immich(), qs=b.app.photos.qs, st=b.app.photos.st, log=lambda m: None)
    return s.run()


# ----- why= and feedback ---------------------------------------------------------------------------------
def test_why_is_optional_and_recorded(b):
    photos(b, 3)
    x = b.frame("next")                                             # an old badge: no why
    code, h, _ = b.call("/frame?dir=next&panel=84&why=b")
    assert code == 200
    y = h["X-Photo-Id"]
    code, h, _ = b.call("/frame?dir=prev&panel=84&why=a")
    assert code == 200 and h["X-Photo-Id"] == x
    assert events(b) == [("next", None, x, None), ("next", "b", y, x), ("prev", "a", x, y)]
    fb = b.app.photos.qs.feedback()
    assert fb[x]["quick_skips"] == 1 and fb[x]["returns"] == 1


def test_bad_why(b):
    photos(b, 1)
    assert b.call("/frame?dir=next&panel=84&why=../x")[0] == 400
    assert b.call("/frame?dir=next&panel=84&why=" + "a" * 33)[0] == 400


def test_report_is_recorded(b):
    photos(b, 3)
    x = b.frame("next")
    code, h, _ = b.call(f"/report?id={x}&panel=84&why=boot", "POST")
    assert code == 200
    assert events(b)[-1] == ("report", "boot", h["X-Photo-Id"], x)
    assert b.app.photos.qs.feedback()[x]["reported"] == 1


def test_preview_isnt_feedback(b):
    photos(b, 2)
    b.frame("next")
    assert b.call("/preview.png?panel=84")[0] == 200
    assert len(events(b)) == 1


# ----- the scorer ----------------------------------------------------------------------------------------
def test_scorer_measures_every_cleared_photo(b):
    ana = b.immich.person("Ana")
    fav = b.immich.add(people=[ana], favorite=True, rating=5)
    plain = b.immich.add(color=(128, 128, 128))
    gone = b.immich.add()
    b.clear(fav, plain, gone)
    b.immich.album(fav)
    del b.immich.assets[gone]                                       # deleted in Immich since it was cleared
    assert score_all(b) == 0
    qs, ver = b.app.photos.qs, b.app.photos.book().version
    feats, sig = qs.features(ver), qs.signals()
    assert set(feats) == {fav, plain}
    assert sig[fav] == {"favorite": True, "rating": 5, "albums": 1, "named": 1}
    assert sig[plain] == {"favorite": False, "rating": None, "albums": 0, "named": 0}
    sc = b.app.photos.book().scores()
    assert sc[fav][1] > sc[plain][1]
    # Nothing left to do on a second run: no Immich calls for previews
    before = len(b.immich.calls)
    score_all(b)
    assert not [c for c in b.immich.calls[before:] if c[1].endswith("/thumbnail")]
    assert not [c for c in b.immich.calls if c[0] != "GET"]         # it only ever reads


def test_scorer_without_album_permission(b):
    aid, = photos(b, 1)
    b.immich.albums_forbidden = True
    score_all(b)
    assert b.app.photos.qs.signals()[aid]["albums"] is None


def test_scorer_skips_a_photo_edited_since_it_was_cleared(b):
    aid, = photos(b, 1)
    b.immich.assets[aid]["thumbhash"] = "edited"
    score_all(b)
    assert b.app.photos.qs.features(b.app.photos.book().version) == {}


def test_score_command_runs_one_at_a_time(b, tmp_path):
    import fcntl
    core.STATE.mkdir(parents=True, exist_ok=True)
    out = []
    with open(core.STATE / "score.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert scorer.run(b.app.cfg, log=out.append) == 0
    assert "another scoring run" in out[0]


# ----- selection -----------------------------------------------------------------------------------------
def test_selection_off_serves_everything(b):
    aids = photos(b, 4)
    score_all(b)
    assert {b.frame("next") for _ in range(30)} == set(aids)


def test_selection_on_serves_only_good_photos(b):
    good = [b.immich.add(favorite=True) for _ in range(3)]
    meh = [b.immich.add() for _ in range(5)]
    b.clear(*good, *meh)
    score_all(b)
    b.app.photos.cfg.update(keep_top_pct=40, min_keep=2)            # the top 3 of 8: the favourites
    assert {timer_next(b) for _ in range(20)} == set(good)
    h = json.loads(b.call("/health", token=None)[2])
    assert h["quality"]["selection"] == "keep_top_pct 40" and h["quality"]["passing"] == 3


def test_selection_falls_back_with_too_few_passing(b):
    aids = photos(b, 4)
    score_all(b)
    b.app.photos.cfg.update(min_score=101, min_keep=1)              # nothing passes
    assert {b.frame("next") for _ in range(30)} == set(aids)
    h = json.loads(b.call("/health", token=None)[2])
    assert "ignored" in h["quality"]["selection"]


def test_quick_skips_count_against_a_photo(b):
    """Skipping the same favourite again and again (B within minutes) drops it out of the top."""
    good = [b.immich.add(favorite=True) for _ in range(3)]
    meh = [b.immich.add() for _ in range(5)]
    b.clear(*good, *meh)
    score_all(b)
    before = b.app.photos.book().scores()
    for _ in range(12):
        b.call("/frame?dir=next&panel=84&why=b")
    after = b.app.photos.book().scores()
    skipped = [a for a in good if b.app.photos.qs.feedback().get(a, {}).get("quick_skips")]
    assert skipped and all(after[a][1] < before[a][1] for a in skipped)
    assert all(after[a][0] == before[a][0] for a in good)            # the e-paper score doesn't change


def test_selection_falls_back_when_the_recheck_refuses_the_good_ones(b):
    ana = b.immich.person("Ana")
    good = [b.immich.add(people=[ana], favorite=True) for _ in range(2)]
    meh = [b.immich.add() for _ in range(3)]
    b.clear(*good, *meh)
    score_all(b)
    b.app.photos.cfg.update(keep_top_pct=40, min_keep=2)
    b.immich.set_hidden(ana)                                         # the good ones may not be shown now
    assert {timer_next(b) for _ in range(10)} <= set(meh)


# ----- /scores and /health ---------------------------------------------------------------------------------
def test_scores_endpoint(b):
    aids = photos(b, 3)
    score_all(b)
    assert get(b, "/scores")[0] == 401
    code, _, body = get(b, "/scores", token=TOKEN)
    s = json.loads(body)
    assert code == 200 and s["scored"] == 3 and s["model"] == "default" and sum(s["epaper"].values()) == 3
    assert not any(a in body.decode() for a in aids)                # ids only with list=1
    s = json.loads(get(b, "/scores?list=1", cookie=f"badge_rate={KEY}")[2])
    assert {p["id"] for p in s["photos"]} == set(aids) and "texture" in s["photos"][0]


def test_health_quality_counts_only(b):
    aids = photos(b, 2)
    score_all(b)
    code, _, body = b.call("/health", token=None)
    h = json.loads(body)
    assert h["quality"]["scored"] == 2 and h["quality"]["selection"] == "off" and h["quality"]["rated"] == 0
    assert not any(a in body.decode() for a in aids)


# ----- the rating page -------------------------------------------------------------------------------------
def test_rating_page_needs_the_key(b):
    photos(b, 1)
    code, h, body = get(b, "/rate")
    assert code == 401 and b"rating link" in body
    assert get(b, "/rate?key=wrong")[0] == 401
    assert get(b, "/rate/next")[0] == 401
    assert get(b, "/rate/next", token=TOKEN)[0] == 401              # the badge's token isn't the rating key
    code, h, _ = get(b, f"/rate?key={KEY}")
    assert code == 303 and h["Location"] == "/rate" and f"badge_rate={KEY}" in h["Set-Cookie"]
    code, h, body = get(b, "/rate", cookie=f"badge_rate={KEY}")
    assert code == 200 and h["Content-Type"].startswith("text/html") and b"/rate/next" in body


def test_rating_round(b):
    ana = b.immich.person("Ana")
    aids = photos(b, 4)
    hidden, = photos(b, 1, people=[ana])
    b.immich.set_hidden(ana)
    score_all(b)
    c = f"badge_rate={KEY}"
    seen = []
    for _ in range(4):
        code, _, body = get(b, "/rate/next", cookie=c)
        n = json.loads(body)
        assert code == 200 and n["id"] in aids and n["id"] not in seen
        code, h, png = get(b, f"/rate/frame.png?id={n['id']}", cookie=c)
        assert code == 200 and png[:8] == b"\x89PNG\r\n\x1a\n"
        code, h, jpg = get(b, f"/rate/photo.jpg?id={n['id']}", cookie=c)
        assert code == 200 and jpg[:2] == b"\xff\xd8"
        code, _, body = get(b, f"/rate/label?id={n['id']}&label={'good' if len(seen) % 2 else 'bad'}",
                            cookie=c, method="POST")
        assert code == 200
        seen.append(n["id"])
    assert json.loads(body) == {"rated": 4, "good": 2, "bad": 2, "goal": 60}
    n = json.loads(get(b, "/rate/next", cookie=c)[2])
    assert n["id"] is None                                          # the hidden person's photo is never offered
    assert get(b, f"/rate/frame.png?id={hidden}", cookie=c)[0] == 404
    assert get(b, f"/rate/label?id={aids[0]}&label=meh", cookie=c, method="POST")[0] == 400
    assert get(b, "/rate/label?id=00000000-0000&label=good", cookie=c, method="POST")[0] == 400
    assert get(b, "/rate/frame.png?id=../x", cookie=c)[0] == 400
    assert b.app.photos.qs.labels() == {a: int(i % 2 == 1) for i, a in enumerate(seen)}


def test_rating_key_is_never_logged(b, capsys):
    photos(b, 1)
    get(b, f"/rate?key={KEY}")
    get(b, f"/rate/next?key={KEY}")
    assert KEY not in capsys.readouterr().err


def test_calibrate_command(b, capsys, monkeypatch):
    from badge_bridge import __main__ as cli
    from badge_bridge import env
    aids = photos(b, 3)
    score_all(b)
    for a in aids:
        b.app.photos.qs.put_label(a, "good")
    monkeypatch.setattr(env, "ensure_config", lambda: b.app.cfg)
    assert cli.main(["calibrate", "--no-save"]) == 0
    out = capsys.readouterr().out
    assert "Ratings: 3 (3 good, 0 bad)" in out and "min_score" in out
    assert not scoring.model_path().exists()

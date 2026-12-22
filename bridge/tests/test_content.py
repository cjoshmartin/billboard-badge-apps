"""Q2: the vision model's content answers (parsing good, bad and partial ones), their cache, the background run
that yields to the check, the check's own pet counts, and how they feed the score. No Ollama: the fake Immich
answers /api/chat, or the ask function is replaced."""
import fcntl, io, json, random, time

import pytest
from PIL import Image

from badge_bridge import content, scoring
from badge_bridge.env import core
from badge_bridge.qstore import QualityStore
from test_api import bridge, immich, photos  # noqa: F401  (fixtures)

GOOD = {"caption": "Two people smiling on a beach.", "subject": "couple", "people": 2, "posed": "yes",
        "faces_clear": "yes", "blurry": "no", "exposure": "good", "accidental": "no", "frame": 8}


# ----- parsing the answer --------------------------------------------------------------------------------
def test_parse_a_good_answer():
    p = content.parse(GOOD)
    assert p["ok"] and p["subject"] == "couple" and p["people"] == 2 and p["frame"] == 8
    assert p["posed"] is True and p["blurry"] is False and p["exposure"] == "good"
    f = content.features(p)
    assert set(f) == set(content.FEATURES)
    assert f["is_couple"] == 1 and sum(f[k] for k in content.SUBJECT_FEATURES) == 1
    assert f["people_n"] == 2 and f["posed"] == 1 and f["bad_exposure"] == 0 and f["frame"] == 8


def test_parse_a_partial_answer():
    p = content.parse({"subject": "landscape", "frame": 6})
    assert p["ok"] and p["people"] is None and p["posed"] is None and p["caption"] is None
    f = content.features(p)
    assert f["is_landscape"] == 1 and f["frame"] == 6
    assert f["people_n"] is None and f["posed"] is None and f["bad_exposure"] is None


@pytest.mark.parametrize("answer", [None, [], "yes", 7, {}, {"caption": "only a caption"},
                                    {"_unreadable": "Expecting value"}, {"subject": "spaceship", "frame": "lots"}])
def test_parse_answers_with_nothing_usable(answer):
    p = content.parse(answer)
    assert not p["ok"]
    assert content.features(p) == dict.fromkeys(content.FEATURES)


def test_parse_odd_values():
    p = content.parse({"subject": " Person ", "people": "3", "frame": 14, "posed": True, "faces_clear": "maybe",
                       "blurry": "No", "exposure": "DARK", "accidental": 1, "caption": "  x " * 200})
    assert p["subject"] == "person" and p["people"] == 3 and p["frame"] == 10      # clipped to 1-10
    assert p["posed"] is True and p["faces_clear"] is None and p["blurry"] is False
    assert p["exposure"] == "dark" and p["accidental"] is None and len(p["caption"]) <= 300
    assert content.features(p)["bad_exposure"] == 1
    assert content.parse({"people": True, "frame": 0})["people"] is None               # a bool isn't a count
    assert content.parse({"frame": 0})["frame"] == 1
    assert content.parse({"people": -2})["people"] == 0
    assert content.parse({"people": 4.0})["people"] == 4 and content.parse({"people": 4.5})["people"] is None
    assert content.features(content.parse({"people": 30}))["people_n"] == 5


def test_the_core_already_asks_screenshot_and_pets():
    """Nothing the check asks is asked again: no screenshot or pet questions in ours."""
    asked = set(content.SCHEMA["properties"])
    assert not asked & {"screenshot", "pets"} and "pet" not in content.SUBJECTS
    assert "screenshot" not in content.SUBJECTS
    assert "screenshot" not in content.PROMPT.lower() and "pet" not in content.PROMPT.lower().split()


def test_version_follows_model_and_prompt(monkeypatch):
    cfg = {"vision_model": "qwen3.5:4b"}
    v = content.version(cfg)
    assert v.startswith(f"c{content.PROMPT_REV}-") and v == content.version(dict(cfg))
    assert content.version({**cfg, "content_model": "other:7b"}) != v
    monkeypatch.setattr(content, "PROMPT", content.PROMPT + " Be brief.")
    assert content.version(cfg) != v


def test_shrink():
    out = io.BytesIO()
    Image.new("RGB", (1440, 1080), (10, 20, 30)).save(out, "JPEG")
    small = Image.open(io.BytesIO(content.shrink(out.getvalue())))
    assert max(small.size) == content.SIDE and small.size[0] > small.size[1]
    tiny = io.BytesIO()
    Image.new("RGB", (300, 200)).save(tiny, "JPEG")
    assert content.shrink(tiny.getvalue()) == tiny.getvalue()


# ----- asking Ollama (the fake one) -----------------------------------------------------------------------
def test_ask_sends_the_schema_and_a_small_photo(immich):
    from fake_immich import jpeg
    immich.vision_answer = GOOD
    cfg = {"vision_url": immich.url, "vision_model": "qwen3.5:4b"}
    assert content.ask(cfg, jpeg()) == GOOD
    _, path, body = immich.calls[-1]
    assert path == "/api/chat" and body["format"] == content.SCHEMA and body["model"] == "qwen3.5:4b"
    assert body["options"]["temperature"] == 0 and body["think"] is False
    import base64
    sent = Image.open(io.BytesIO(base64.b64decode(body["messages"][0]["images"][0])))
    assert max(sent.size) == content.SIDE
    assert content.ask({**cfg, "content_model": "other:7b"}, jpeg()) and immich.calls[-1][2]["model"] == "other:7b"


def test_ask_errors(immich, monkeypatch):
    from fake_immich import jpeg
    cfg = {"vision_url": immich.url, "vision_model": "m"}
    immich.vision_answer = "not json"           # the fake sends json.dumps of it: a JSON string, not an object
    with pytest.raises(ValueError):
        content.ask(cfg, jpeg())
    with pytest.raises(OSError):
        content.ask({**cfg, "vision_url": "http://127.0.0.1:9"}, jpeg())

    class Reply:
        status = 200

        def read(self):
            return b'{"done": true}'                                # a reply with no message in it

    class Conn:
        def __init__(self, *a, **kw):
            pass

        def request(self, *a):
            pass

        def getresponse(self):
            return Reply()

        def close(self):
            pass
    monkeypatch.setattr(content.http.client, "HTTPConnection", Conn)
    with pytest.raises(ValueError):
        content.ask(cfg, jpeg())
    Reply.status, Reply.read = 500, lambda self: b'{"error": "mlx runner failed"}'
    with pytest.raises(OSError):                                    # a model crash: the run stops, nothing kept
        content.ask(cfg, jpeg())


# ----- the cache and the background run --------------------------------------------------------------------
class Asked:
    def __init__(self, answer=GOOD):
        self.answer, self.n = answer, 0

    def __call__(self, cfg, jpeg):
        self.n += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def asker(b, ask, **kw):
    kw.setdefault("check_running", lambda: False)
    kw.setdefault("check_due", lambda cfg: False)
    return content.Asker(b.app.cfg, b.app.photos.immich(), b.app.photos.qs, b.app.photos.st, log=lambda m: None,
                         ask=ask, sleep=lambda s: None, **kw)


def test_answers_are_cached_per_photo_and_version(bridge):
    aids = photos(bridge, 3)
    ask = Asked()
    assert asker(bridge, ask).run() == 0 and ask.n == 3
    qs, ver = bridge.app.photos.qs, content.version(bridge.app.cfg)
    assert set(qs.content(ver)) == set(aids) and len(qs.content_secs(ver)) == 3
    asker(bridge, ask).run()
    assert ask.n == 3                                               # nothing asked twice
    bridge.app.cfg["content_model"] = "another:model"               # a new model: asked again, the old kept
    asker(bridge, ask).run()
    assert ask.n == 6 and set(qs.content(ver)) == set(aids)
    bridge.app.cfg["content_model"] = None
    bridge.immich.assets[aids[0]]["thumbhash"] = "edited"           # edited in Immich: skipped, like the frame does
    st = bridge.app.photos.st
    st.record(bridge.immich._asset(aids[0]), bridge.app.photos.version, True, "", 0)
    asker(bridge, ask).run()
    assert ask.n == 7 and qs.has_content(aids[0], ver, "edited")


def test_unreadable_answer_is_kept_and_not_asked_again(bridge):
    aid, = photos(bridge, 1)
    ask = Asked(ValueError("Expecting value"))
    assert asker(bridge, ask).run() == 0
    ans = bridge.app.photos.qs.content(content.version(bridge.app.cfg))[aid]
    assert "_unreadable" in ans and not content.parse(ans)["ok"]
    asker(bridge, ask).run()
    assert ask.n == 1


def test_run_stops_when_ollama_is_down(bridge):
    photos(bridge, 3)
    ask = Asked(OSError("connection refused"))
    assert asker(bridge, ask).run() == 1 and ask.n == 1
    assert bridge.app.photos.qs.content(content.version(bridge.app.cfg)) == {}


def test_run_yields_to_the_check(bridge):
    photos(bridge, 2)
    states = iter([True, True, False])                              # the check runs, then finishes
    seen = []
    ask = Asked()

    def running():
        r = next(states, False)
        seen.append(r)
        return r
    a = asker(bridge, ask, check_running=running)
    a.run()
    assert ask.n == 2 and a.waits == 2 and seen[:3] == [True, True, False]
    photos(bridge, 1)
    a = asker(bridge, ask, check_running=lambda: True)
    assert a.run(minutes=0.0001) == 0 and ask.n == 2                # the check outlasted the run: nothing asked
    a = asker(bridge, ask, check_due=lambda cfg: True)
    a.run(minutes=0.0001)
    assert ask.n == 2


def test_check_running_reads_the_checks_lock(tmp_path):
    assert not content.check_running(tmp_path)
    with open(tmp_path / "screen.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert content.check_running(tmp_path)
    assert not content.check_running(tmp_path)


def test_check_due(tmp_path):
    cfg = {"check_every_minutes": 10}
    assert not content.check_due(cfg, tmp_path)                    # never ran
    (tmp_path / "last_check.json").write_text(json.dumps({"finished": 1000.0}))
    assert not content.check_due(cfg, tmp_path, now=1000 + 300)
    assert content.check_due(cfg, tmp_path, now=1000 + 590)
    assert content.check_due(cfg, tmp_path, now=1000 + 650)
    assert not content.check_due(cfg, tmp_path, now=1000 + 900)    # it didn't start after all: carry on


def test_content_command_one_at_a_time_and_off_switch(bridge):
    core.STATE.mkdir(parents=True, exist_ok=True)
    out = []
    assert content.run({**bridge.app.cfg, "content_score": False}, log=out.append) == 0
    assert "off" in out[-1]
    with open(core.STATE / "content.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert content.run(bridge.app.cfg, log=out.append) == 0
    assert "another content run" in out[-1]


# ----- the check's pet counts, and the score ---------------------------------------------------------------
def test_pets_come_from_the_checks_answers(bridge):
    a, b_, c = photos(bridge, 3)
    st, cfg = bridge.app.photos.st, bridge.app.cfg
    extras = core.extra_version(cfg)
    st.set_extras(a, extras, False, 2)
    st.set_extras(b_, extras, False, 0)                             # c: not asked yet
    assert content.check_pets(st.db, cfg) == {a: 2, b_: 0}
    from test_quality_api import score_all
    score_all(bridge)
    table = bridge.app.photos.book().table()
    assert table[a]["pets"] == 2 and table[b_]["pets"] == 0 and table[c]["pets"] is None


def test_missing_content_counts_as_typical():
    m = scoring.default_model()
    m["combined"]["terms"]["frame"] = [1.0, 5.0, 2.0]
    m["combined"]["terms"]["pets"] = [1.0, 0.2, 0.5]
    base = {k: mu for k, (w, mu, sd) in scoring.DEFAULT_EPAPER.items()}
    x = scoring.rows({"p": base}, {}, {})["p"]
    assert x["frame"] is None and x["pets"] is None
    y = scoring.rows({"p": base}, {}, {}, {"p": GOOD}, {"p": 1})["p"]
    assert y["frame"] == 8 and y["pets"] == 1
    assert scoring.score(m["combined"], x) == scoring.score(scoring.default_model()["combined"], x)
    assert scoring.score(m["combined"], y) > scoring.score(m["combined"], x)
    stats = scoring.pool_stats({"a": x, "b": y, "c": {**y, "frame": 2}}, ("frame",))
    assert stats["frame"] == (5.0, 3.0)                             # None left out of the anchors


def test_calibrate_learns_content():
    """Josh likes photos the model rates frame-worthy, and photos with pets; the e-paper features are noise."""
    rnd = random.Random(7)
    table, labels = {}, {}
    for i in range(300):
        frame = rnd.randint(1, 10)
        pets = int(rnd.random() < 0.2)
        x = {k: mu + rnd.gauss(0, sd) for k, (w, mu, sd) in scoring.DEFAULT_EPAPER.items()}
        x.update(scoring.signal_values(None, None))
        x.update(content.features(content.parse({**GOOD, "frame": frame})))
        x["pets"] = pets
        table[f"p{i}"] = x
        labels[f"p{i}"] = int(frame + 4 * pets + rnd.gauss(0, 2) > 7)
    model, lines = scoring.calibrate(table, labels)
    t = model["combined"]["terms"]
    assert t["frame"][0] > 0.5 and t["pets"][0] > 0.3
    text = "\n".join(lines)
    assert "content" in text and "cross-validated AUC" in text
    cv = {l.split(" fit")[0].strip(): float(l.split()[-1]) for l in lines if "cross-validated AUC" in l}
    assert cv["combined"] > cv["e-paper"] + 0.2


def test_content_answers_and_captions_stay_off_the_api(bridge):
    aids = photos(bridge, 2)
    asker(bridge, Asked()).run()
    code, _, body = bridge.call("/health", token=None)
    h = json.loads(body)
    assert h["quality"]["described"] == 2 and "last_content" in h["quality"]
    assert "beach" not in body.decode() and not any(a in body.decode() for a in aids)
    code, _, body = bridge.call("/scores?list=1")
    assert code == 200 and "beach" not in body.decode()           # features only, never the caption

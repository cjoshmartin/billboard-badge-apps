"""The HTTP API against a fake Immich: the re-check before serving, reports, history and the token."""
import json, shutil, threading, time, urllib.error, urllib.request

import pytest

from badge_bridge import frame
from badge_bridge.env import BRIDGE_DEFAULTS, core, screen
from badge_bridge.server import App, serve
from fake_immich import FakeImmich

TOKEN = "test-token"


@pytest.fixture
def immich():
    f = FakeImmich()
    yield f
    f.close()


@pytest.fixture
def bridge(tmp_path, monkeypatch, immich):
    monkeypatch.setattr(core, "STATE", tmp_path / "state")
    monkeypatch.setattr(screen, "STATE", tmp_path / "state")
    cfg = {**core.DEFAULTS, **BRIDGE_DEFAULTS, "immich_url": immich.url, "vision_url": immich.url,
           "token": TOKEN, "pool_target": 1000}
    app, httpd = serve(App(cfg, keychain=lambda: "test-key"), "127.0.0.1", 0, checker=False)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    b = Bridge(app, f"http://127.0.0.1:{httpd.server_address[1]}", immich)
    yield b
    httpd.shutdown()
    httpd.server_close()


class Bridge:
    def __init__(self, app, url, immich):
        self.app, self.url, self.immich = app, url, immich

    def clear(self, *aids):
        """Record photos as cleared by the background check (the vision model's part is screen.py's)."""
        st, ver = self.app.photos.st, self.app.photos.version
        for aid in aids:
            st.record(self.immich._asset(aid), ver, True, "", len(self.immich.faces[aid]))

    def call(self, path, method="GET", token=TOKEN):
        req = urllib.request.Request(self.url + path, method=method, data=b"" if method == "POST" else None)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def frame(self, d="next", badge=None):
        code, h, body = self.call(f"/frame?dir={d}&panel=b1" + (f"&badge={badge}" if badge else ""))
        assert code == 200, body
        return h["X-Photo-Id"]


def photos(b, n, **kw):
    aids = [b.immich.add(**kw) for _ in range(n)]
    b.clear(*aids)
    return aids


# ----- token -------------------------------------------------------------------------------------------
def test_token_required_everywhere_but_health(bridge):
    photos(bridge, 1)
    for path, method in (("/frame?dir=next&panel=b1", "GET"), ("/report?id=abcdef12", "POST"),
                         ("/preview.png?panel=b1", "GET")):
        assert bridge.call(path, method, token=None)[0] == 401
        assert bridge.call(path, method, token="wrong")[0] == 401
    code, _, body = bridge.call("/health", token=None)
    assert code == 200 and json.loads(body)["cleared"] == 1


def test_health_has_no_photo_data(bridge):
    aids = photos(bridge, 2)
    _, _, body = bridge.call("/health", token=None)
    h = json.loads(body)
    assert h["ok"] and h["cleared"] == 2 and h["problem"] is None
    assert not any(a in body.decode() for a in aids)


def test_health_without_key(bridge):
    def no_key():
        raise core.ImmichError("no Immich API key is stored yet")
    bridge.app.keychain = no_key
    h = json.loads(bridge.call("/health", token=None)[2])
    assert not h["ok"] and "no Immich API key" in h["problem"]


# ----- frames ------------------------------------------------------------------------------------------
def test_frame_format(bridge):
    aid, = photos(bridge, 1)
    code, h, body = bridge.call("/frame?dir=next&panel=b1")
    assert code == 200 and len(body) == 161280 and h["Content-Type"] == "application/octet-stream"
    assert h["X-Photo-Id"] == aid and h["X-Mixed"] in ("0", "1")
    kinds = frame.unpack(body)
    assert frame.RED in kinds and frame.BLACK in kinds       # the fake photo has a red and a dark patch
    code, h, body = bridge.call("/frame?dir=current&panel=84")
    assert code == 200 and len(body) == 161280 and h["X-Mixed"] == "0"
    assert frame.GRAY not in frame.unpack(body)


def test_frame_sends_the_macs_utc_offset(bridge):
    """Optional, as the stub sends it: seconds east of UTC, so the badge can log local times."""
    photos(bridge, 1)
    for path, method in (("/frame?dir=next&panel=84", "GET"), ("/frame?dir=current&panel=b1", "GET")):
        code, h, _ = bridge.call(path, method)
        assert code == 200 and int(h["X-Utc-Offset"]) == time.localtime().tm_gmtoff


def test_frame_names_the_status_corner(bridge):
    """S1: X-Status-Corner says where the badge should draw its battery / next-refresh label."""
    ana = bridge.immich.person("Ana")
    photos(bridge, 1, people=[ana])
    photos(bridge, 1)                                       # something to move on to after the report
    for path, method in (("/frame?dir=next&panel=84", "GET"), ("/frame?dir=current&panel=b1", "GET")):
        code, h, _ = bridge.call(path, method)
        assert code == 200 and h["X-Status-Corner"] in ("tl", "tr", "bl", "br")
    fr = bridge.app.photos.frame(bridge.app.photos.choose("badge", "current"), "b1")
    assert h["X-Status-Corner"] == fr.status_corner
    code, h, _ = bridge.call(f"/report?id={h['X-Photo-Id']}&panel=b1", "POST")
    assert code == 200 and h["X-Status-Corner"] in ("tl", "tr", "bl", "br")


def test_bad_arguments(bridge):
    photos(bridge, 1)
    assert bridge.call("/frame?dir=next&panel=b2")[0] == 400
    assert bridge.call("/frame?dir=sideways&panel=b1")[0] == 400
    assert bridge.call("/frame?dir=next&panel=b1&badge=../x")[0] == 400
    assert bridge.call("/report?id=../../etc", "POST")[0] == 400
    assert bridge.call("/nope")[0] == 404
    assert bridge.call("/frame", "POST")[0] == 405


def test_nothing_to_show(bridge):
    code, _, body = bridge.call("/frame?dir=next&panel=b1")
    assert code == 503 and b"nothing to show" in body


def test_names_label_drawn_for_named_people(bridge):
    ana = bridge.immich.person("Ana")
    aid, = photos(bridge, 1, people=[ana])
    photo = bridge.app.photos.choose("badge", "current")
    fr = bridge.app.photos.frame(photo, "b1")
    assert fr.label == "Ana"
    nobody = bridge.immich.person("")
    bid, = photos(bridge, 1, people=[nobody])
    bridge.app.photos.st.block(aid, "test")
    fr = bridge.app.photos.frame(bridge.app.photos.choose("badge", "next"), "b1")
    assert fr.label == ""                                   # named people only


# ----- the re-check before serving --------------------------------------------------------------------
def test_person_hidden_after_clearing_is_never_served(bridge):
    ana, ben = bridge.immich.person("Ana"), bridge.immich.person("Ben")
    a_ana, a_ben = photos(bridge, 1, people=[ana])[0], photos(bridge, 1, people=[ben])[0]
    bridge.immich.set_hidden(ana)                           # hidden in Immich after both were cleared
    seen = {bridge.frame("next") for _ in range(12)}
    assert a_ana not in seen and seen == {a_ben}
    # With only the hidden person's photo left, nothing is served rather than it
    bridge.app.photos.st.block(a_ben, "test")
    assert bridge.call("/frame?dir=next&panel=b1")[0] == 503


def test_hidden_person_dropped_from_history(bridge):
    ana = bridge.immich.person("Ana")
    first, = photos(bridge, 1, people=[ana])
    assert bridge.frame("next") == first
    others = photos(bridge, 1)
    assert bridge.frame("next") == others[0]
    bridge.immich.set_hidden(ana)
    assert bridge.frame("prev") == others[0]                # stays put rather than go back to her
    bridge.app.photos.st.block(others[0], "test")
    assert bridge.call("/frame?dir=current&panel=b1")[0] == 503


def test_recheck_refuses_changed_photo_tag_and_text(bridge):
    edited, tagged, passport, ok = photos(bridge, 4)
    bridge.immich.assets[edited]["thumbhash"] = "changed"
    tid = "t1"
    bridge.immich.tags[tid] = "Screensaver/Nudity"         # reported on the PC
    bridge.immich.tag_assets[tid] = {tagged}
    bridge.immich.ocr[passport] = [{"text": "PASSPORT"}, {"text": "Date of birth"}]
    assert {bridge.frame("next") for _ in range(12)} == {ok}


def test_preview_refuses_a_photo_that_may_not_be_shown(bridge):
    ana = bridge.immich.person("Ana")
    aid, = photos(bridge, 1, people=[ana])
    code, h, body = bridge.call(f"/preview.png?id={aid}&panel=b1")
    assert code == 200 and h["Content-Type"] == "image/png" and body[:8] == b"\x89PNG\r\n\x1a\n"
    bridge.immich.set_hidden(ana)
    assert bridge.call(f"/preview.png?id={aid}&panel=b1")[0] == 404
    assert bridge.call("/preview.png?id=00000000-0000&panel=b1")[0] == 404     # never cleared


# ----- reports -----------------------------------------------------------------------------------------
def test_report_tags_blocks_and_moves_on(bridge):
    aids = photos(bridge, 3)
    shown = bridge.frame("next")
    code, h, body = bridge.call(f"/report?id={shown}&panel=b1", "POST")
    assert code == 200 and len(body) == 161280 and h["X-Photo-Id"] != shown and h["X-Reported"] == "tagged"
    assert bridge.immich.tagged(shown) == ["Screensaver/Badge"]
    assert bridge.app.photos.st.is_blocked(shown)
    assert shown not in {bridge.frame("next") for _ in range(12)}
    assert shown not in {bridge.frame("prev") for _ in range(12)}
    assert set(aids) - {shown}


def test_report_queued_when_immich_is_down(bridge):
    a, b = photos(bridge, 2)
    shown = bridge.frame("next")
    bridge.immich.fail = True
    code, h, _ = bridge.call(f"/report?id={shown}&panel=b1", "POST")
    assert code == 503                                      # can't re-check a next photo either
    assert bridge.app.photos.st.is_blocked(shown)
    assert bridge.app.photos.st.db.execute("SELECT op, args FROM pending").fetchall() == \
        [("add_tag", json.dumps([shown, "badge"]))]
    bridge.immich.fail = False
    assert bridge.frame("next") != shown                    # the queued tag is sent on the next request
    assert bridge.immich.tagged(shown) == ["Screensaver/Badge"]
    assert bridge.app.photos.st.db.execute("SELECT count(*) FROM pending").fetchone()[0] == 0


# ----- history -----------------------------------------------------------------------------------------
def test_prev_next_history(bridge):
    photos(bridge, 6)
    a, b, c = (bridge.frame("next") for _ in range(3))
    assert len({a, b, c}) == 3
    assert bridge.frame("current") == c
    assert bridge.frame("prev") == b
    assert bridge.frame("prev") == a
    assert bridge.frame("prev") == a                        # the oldest stays
    assert bridge.frame("next") == b
    assert bridge.frame("next") == c
    d = bridge.frame("next")                                # a new pick from the pool
    assert d != c
    assert bridge.frame("prev") == c
    assert bridge.frame("next") == d


def test_history_per_badge_and_capped(bridge):
    photos(bridge, 3)
    bridge.app.photos.cfg["history"] = 5
    for _ in range(9):
        bridge.frame("next", badge="one")
    h = bridge.app.photos.history("one")
    assert len(h["items"]) == 5 and h["pos"] == 4
    assert bridge.app.photos.history("two") == {"items": [], "pos": -1}
    assert (core.STATE / "history-one.json").exists()


def test_next_avoids_repeating_the_current_photo(bridge):
    photos(bridge, 2)
    ids = [bridge.frame("next") for _ in range(10)]
    assert all(x != y for x, y in zip(ids, ids[1:]))


# ----- the background check, end to end -------------------------------------------------------------
@pytest.mark.skipif(not shutil.which("tesseract"), reason="needs tesseract")
def test_background_check_clears_photos(bridge, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "CONFIG", tmp_path / "config.json")
    core.CONFIG.write_text(json.dumps(bridge.app.cfg))     # screen.run reads its settings from the file
    ana, hidden = bridge.immich.person("Ana"), bridge.immich.person("Hid", hidden=True)
    good = bridge.immich.add(people=[ana])
    secret = bridge.immich.add(people=[hidden])
    doc = bridge.immich.add(people=[ana], text="routing number 123")
    core.STATE.mkdir(parents=True, exist_ok=True)
    screen.run(minutes=1, limit=5, log=lambda *_: None)
    ver = bridge.app.photos.version
    cleared = {r[0] for r in bridge.app.photos.st.db.execute("SELECT id FROM checked WHERE ok=1 AND version=?", (ver,))}
    assert cleared == {good}
    assert secret not in cleared and doc not in cleared
    assert [c for c in bridge.immich.calls if c[1] == "/api/chat"]          # the vision model was asked
    # A "maybe" from the model keeps a photo out
    bridge.immich.vision_answer = {**bridge.immich.vision_answer, "smoking": "maybe"}
    later = bridge.immich.add(people=[ana])
    screen.run(minutes=1, limit=5, log=lambda *_: None)
    assert bridge.app.photos.cleared_row(later) is None
    assert bridge.frame("next") == good

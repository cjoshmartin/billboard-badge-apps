"""The stub frame server speaks the B1 contract (A1). No network beyond localhost."""

import importlib.util
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("stub_server", HERE.parent / "stub_server.py")
stub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stub)

TOKEN = "test-token"


@pytest.fixture(scope="module")
def server():
    srv = stub.make_server("127.0.0.1", 0, TOKEN)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield "http://127.0.0.1:%d" % srv.server_address[1], srv
    srv.shutdown()
    srv.server_close()


def call(base, path, method="GET", token=TOKEN):
    req = urllib.request.Request(base + path, method=method, data=b"" if method == "POST" else None)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.status, dict(r.headers), r.read()


def test_health_needs_no_token(server):
    base, _ = server
    code, _, body = call(base, "/health", token=None)
    assert code == 200 and json.loads(body)["ok"] is True


@pytest.mark.parametrize("path,method", [("/frame?dir=next&panel=b1", "GET"), ("/report?id=x", "POST")])
def test_token_required(server, path, method):
    base, _ = server
    for token in (None, "wrong"):
        with pytest.raises(urllib.error.HTTPError) as e:
            call(base, path, method, token=token)
        assert e.value.code == 401


def test_frame_size_and_headers(server):
    base, _ = server
    code, h, body = call(base, "/frame?dir=current&panel=b1")
    assert code == 200
    assert len(body) == stub.FRAME_BYTES == 161280
    assert h["Content-Type"] == "application/octet-stream"
    assert h["X-Photo-Id"]
    assert h["X-Mixed"] in ("0", "1")
    assert "Date" in h


def test_status_corner_header(server):
    base, _ = server
    for _ in range(len(stub.FRAMES)):
        _, h, _ = call(base, "/frame?dir=next&panel=84")
        assert h["X-Status-Corner"] == stub.STATUS_CORNERS[h["X-Photo-Id"].rsplit("-", 1)[0]]


def test_next_prev_current(server):
    base, _ = server
    ids = lambda d: call(base, "/frame?dir=%s&panel=b1" % d)[1]["X-Photo-Id"]
    a = ids("current")
    b = ids("next")
    assert b != a
    assert ids("current") == b
    assert ids("prev") == a
    assert ids("next") == b


def test_report_answers_like_next(server):
    base, srv = server
    cur = call(base, "/frame?dir=current&panel=b1")[1]["X-Photo-Id"]
    code, h, body = call(base, "/report?id=%s" % cur, "POST")
    assert code == 200 and len(body) == stub.FRAME_BYTES
    assert h["X-Photo-Id"] != cur
    assert srv.RequestHandlerClass.stub.reported[-1] == cur


def test_bad_dir_is_400(server):
    base, _ = server
    with pytest.raises(urllib.error.HTTPError) as e:
        call(base, "/frame?dir=sideways&panel=b1")
    assert e.value.code == 400


def test_bit_order_msb_is_leftmost():
    # The orientation frame has 1-px black lines at x = 0, 7, 8, 959 on every row
    black, red, _ = stub.kinds_to_planes(stub.frame_orientation(0, "00:00:00"))
    row = 300  # a row clear of the label and blocks except the lines
    line = black[row * 120:(row + 1) * 120]
    assert line[0] == 0b10000001  # x = 0 (MSB) and x = 7 (LSB)
    assert line[1] & 0x80  # x = 8
    assert line[119] & 0x01  # x = 959
    # Red block (16..79, 16..79): row 20, bytes 2..9 all ink, black plane clear there
    assert red[20 * 120 + 2:20 * 120 + 10] == b"\xff" * 8
    assert black[20 * 120 + 2:20 * 120 + 10] == b"\x00" * 8


def test_gray_is_both_bits_and_mixed_only_on_b1():
    img = stub.Image.new("L", (stub.W, stub.H), stub.GRAY)
    black, red, mixed = stub.kinds_to_planes(img, "b1")
    assert mixed and black == red == b"\xff" * stub.PLANE_BYTES
    black, red, mixed = stub.kinds_to_planes(img, "84")
    assert not mixed and red == b"\x00" * stub.PLANE_BYTES
    assert black[:1] == b"\x55"  # 50 % checker, no gray on an '84


def test_84_frames_never_overlap(server):
    base, _ = server
    for _ in range(len(stub.FRAMES)):
        _, h, body = call(base, "/frame?dir=next&panel=84")
        assert h["X-Mixed"] == "0"
        b, r = body[:stub.PLANE_BYTES], body[stub.PLANE_BYTES:]
        assert not any(x & y for x, y in zip(b, r))


def test_report_says_tagged(server):
    base, _ = server
    _, h, _ = call(base, "/report?id=abc", "POST")
    assert h["X-Reported"] == "tagged"


def test_defaults_and_per_badge_position(server):
    base, _ = server
    one = lambda q: call(base, "/frame?" + q)[1]["X-Photo-Id"]
    a0 = one("dir=current&badge=a")
    b0 = one("dir=current&badge=b")
    assert a0 == b0
    a1 = one("badge=a")  # dir defaults to next
    assert a1 != a0
    assert one("dir=current&badge=b") == b0  # b didn't move


def test_unavailable_is_503_json():
    srv = stub.make_server("127.0.0.1", 0, TOKEN, unavailable=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    try:
        for path, method in (("/frame?dir=next", "GET"), ("/report?id=x", "POST")):
            with pytest.raises(urllib.error.HTTPError) as e:
                call(base, path, method)
            assert e.value.code == 503
            assert "error" in json.loads(e.value.read())
        assert srv.RequestHandlerClass.stub.reported == []
    finally:
        srv.shutdown()
        srv.server_close()

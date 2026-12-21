"""Photos app logic on CPython (A1): wake decisions, battery, the HTTP client
against the stub server, dates, the log."""

import importlib.util
import sys
import threading
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "badge"))
import _photos_core as core  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "stub_server", HERE.parents[2] / "bridge" / "stub_server.py")
stub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stub)

TOKEN = "t0ken"

# ---------------------------------------------------------------- wake


@pytest.mark.parametrize("rc,wr,ext1,kind", [
    (4, 4, 0, "timer"),
    (4, 3, 1 << 16, "b"),
    (4, 3, 1 << 0, "boot"),
    (4, 3, 1 << 15, "menu_minus"),
    (4, 3, (1 << 16) | 1, "b"),  # two at once: B wins
    (4, 3, 0, "button"),
    (4, 2, 0, "button"),
    (4, 0, 0, "reset"),
    (1, 0, 1 << 16, "power_on"),  # a stale ext1 status is ignored after a reset
    (2, 0, 0, "reset"),  # machine.reset()
    (5, 0, 0, "reset"),  # soft reset
    (3, 0, 0, "reset"),  # watchdog
])
def test_wake_kind(rc, wr, ext1, kind):
    assert core.wake_kind(rc, wr, ext1) == kind


def test_actions_follow_the_plan():
    # D-8, D-12 and the A1 table
    assert core.ACTIONS["timer"] == "next"
    assert core.ACTIONS["b"] == "next"
    assert core.ACTIONS["a"] == "prev"
    assert core.ACTIONS["boot"] == "report"
    assert core.ACTIONS["menu_minus"] == "switcher"
    assert core.ACTIONS["power_on"] == core.ACTIONS["reset"] == "current"
    # The timer wake sleeps straight away; button wakes keep the 60 s window
    assert "timer" not in core.INTERACTIVE
    assert {"a", "b", "boot"} <= set(core.INTERACTIVE)
    assert set(core.ACTIONS) >= set(core.INTERACTIVE)


def test_wake_pins_and_registers():
    assert core.WAKE_PINS == (0, 15, 16)  # not 39 (User A) or 40: not RTC pins
    assert core.PAD_REGS[15] == 0x600084C0  # the calendar's verified GPIO15 pad
    assert core.PAD_REGS[16] == core.PAD_REGS[15] + 4
    assert core.PAD_REGS[0] == core.PAD_REGS[15] - 15 * 4

# ---------------------------------------------------------------- battery


def test_no_battery_on_usb_is_not_low():
    # P0: this badge reads ~2.41 V at the pin on USB with no cell
    b = core.battery_from_uv(2407000)
    assert b == {"mv": 4814, "pct": None, "usb": True}
    assert not core.is_low(b) and not core.is_low(b, was_low=True)


def test_calendar_usb_reading_is_usb():
    assert core.battery_from_uv(2165000)["usb"]  # 4.33 V at the regulator


def test_cell_levels():
    full = core.battery_from_uv(2100000)  # 4.20 V
    assert full == {"mv": 4200, "pct": 100, "usb": False}
    assert core.battery_from_uv(1845000)["pct"] == 10  # 3.69 V
    low = core.battery_from_uv(1830000)  # 3.66 V
    assert low["pct"] < 10 and core.is_low(low)
    mid = core.battery_from_uv(1860000)  # 3.72 V ~ 17 %
    assert not core.is_low(mid)
    hyst = core.battery_from_uv(1853000)  # 3.706 V ~ 14 %
    assert not core.is_low(hyst) and core.is_low(hyst, was_low=True)


def test_absurd_readings_are_unknown():
    assert core.battery_from_uv(0) is None
    assert core.battery_from_uv(None) is None
    assert core.battery_from_uv(3300000) is None  # 6.6 V
    assert not core.is_low(None)

# ---------------------------------------------------------------- HTTP against the stub


@pytest.fixture(scope="module")
def server():
    srv = stub.make_server("127.0.0.1", 0, TOKEN)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % srv.server_address[1], srv
    srv.shutdown()
    srv.server_close()


def planes():
    return bytearray(core.PLANE_BYTES), bytearray(core.PLANE_BYTES)


def test_request_fills_the_planes(server):
    url, _ = server
    black, red = planes()
    res = core.request(url, TOKEN, "GET", core.frame_path("current", "b1"), black, red)
    assert res["id"].startswith("stub-")
    assert isinstance(res["mixed"], bool)
    assert core.parse_http_date(res["date"])
    assert isinstance(res["utc_offset"], int)
    assert any(black) and len(black) == core.PLANE_BYTES


def test_request_next_prev_report(server):
    url, srv = server
    black, red = planes()
    get = lambda d: core.request(url, TOKEN, "GET", core.frame_path(d, "b1"), black, red)["id"]
    a = get("current")
    b = get("next")
    assert a != b and get("prev") == a
    rep = core.request(url, TOKEN, "POST", core.report_path(a), black, red)
    assert rep["id"] != a
    assert srv.RequestHandlerClass.stub.reported[-1] == a


def test_request_bad_token(server):
    url, _ = server
    with pytest.raises(core.BridgeError) as e:
        core.request(url, "nope", "GET", core.frame_path("next", "b1"), *planes())
    assert e.value.kind == "auth"


def test_request_server_down():
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens here now
    with pytest.raises(core.BridgeError) as e:
        core.request("http://127.0.0.1:%d" % port, TOKEN, "GET", core.frame_path("next", "b1"),
                     *planes(), timeout_s=2)
    assert e.value.kind == "connect"


def test_request_short_body():
    import socket

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    def serve():
        c, _ = srv.accept()
        c.recv(4096)
        c.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 161280\r\nX-Photo-Id: x\r\n\r\n" + b"\0" * 1000)
        c.close()

    threading.Thread(target=serve, daemon=True).start()
    with pytest.raises(core.BridgeError) as e:
        core.request("http://127.0.0.1:%d" % port, TOKEN, "GET", "/frame", *planes(), timeout_s=5)
    srv.close()
    assert e.value.kind == "short"


def test_parse_url():
    assert core.parse_url("http://192.168.1.x:8765") == ("192.168.1.x", 8765, "")
    assert core.parse_url("http://host/pre/") == ("host", 80, "/pre")
    for bad in ("", None, "https://h:1", "http://:80"):
        with pytest.raises(core.BridgeError):
            core.parse_url(bad)


def test_report_path_quotes():
    assert core.report_path("abc-123") == "/report?id=abc-123"
    assert core.report_path("a b&c") == "/report?id=a%20b%26c"
    assert core.report_path("x", "84", "photo frame") == "/report?id=x&panel=84&badge=photo%20frame"
    assert core.frame_path("next", "b1") == "/frame?dir=next&panel=b1"
    assert core.frame_path("prev", "84", "pf") == "/frame?dir=prev&panel=84&badge=pf"


def test_paths_say_why():
    """Q1: the wake that made the request, for the bridge's feedback; left out when unknown."""
    assert core.frame_path("next", "84", "pf", "timer") == "/frame?dir=next&panel=84&badge=pf&why=timer"
    assert core.frame_path("next", "84", None, "b") == "/frame?dir=next&panel=84&why=b"
    assert core.frame_path("current", "b1", why="menu_idle") == "/frame?dir=current&panel=b1&why=menu_idle"
    assert core.report_path("x", "84", "pf", "boot") == "/report?id=x&panel=84&badge=pf&why=boot"
    assert core.frame_path("next", "84", "pf", None) == "/frame?dir=next&panel=84&badge=pf"
    for wake in core.ACTIONS:                                   # every wake kind is a plain word
        assert core._quote(wake) == wake


def test_request_503_is_unavailable():
    srv = stub.make_server("127.0.0.1", 0, TOKEN, unavailable=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with pytest.raises(core.BridgeError) as e:
            core.request("http://127.0.0.1:%d" % srv.server_address[1], TOKEN, "GET",
                         core.frame_path("next", "b1"), *planes())
        assert e.value.kind == "unavailable" and "503" in str(e.value)
    finally:
        srv.shutdown()
        srv.server_close()


def test_request_report_header_and_badge(server):
    url, _ = server
    black, red = planes()
    res = core.request(url, TOKEN, "POST", core.report_path("stub-x", "b1", "pf"), black, red)
    assert res["reported"] == "tagged"
    res = core.request(url, TOKEN, "GET", core.frame_path("current", "84", "pf"), black, red)
    assert res["mixed"] is False

# ---------------------------------------------------------------- time and log


def test_http_date():
    assert core.parse_http_date("Sun, 20 Dec 2026 18:05:09 GMT") == (2026, 12, 20, 18, 5, 9)
    assert core.parse_http_date("garbage") is None
    assert core.parse_http_date("Sat, 01 Jan 2000 00:00:00 GMT") is None


def test_weekday_matches_python():
    import datetime

    for y, m, d in ((2026, 12, 20), (2024, 2, 29), (2000, 1, 1), (2027, 3, 1)):
        assert core.weekday(y, m, d) == datetime.date(y, m, d).weekday()


def test_status_line():
    assert core.fmt_since((2026, 12, 20, 18, 5, 0)) == "Dec 20 18:05"
    assert core.status_line("Dec 20 18:05") == "Bridge unreachable since Dec 20 18:05"
    assert "unknown" in core.status_line(None)
    assert not core.clock_ok((2000, 1, 1, 0, 0, 0))


def test_csv_line_and_trim():
    line = core.csv_line({"time": "t", "wake": "timer", "result": "connect: a,b", "usb": True,
                          "mv": 4814})
    cols = line.strip().split(",")
    assert len(cols) == len(core.LOG_FIELDS)
    assert cols[core.LOG_FIELDS.index("result")] == "connect: a;b"
    assert cols[core.LOG_FIELDS.index("usb")] == "1"
    lines = ["head\n"] + ["%d\n" % i for i in range(800)]
    kept = core.keep_last(lines)
    assert kept[0] == "head\n" and len(kept) == 501 and kept[-1] == "799\n"

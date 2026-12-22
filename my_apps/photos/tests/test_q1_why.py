"""Q1: the Photos app tells the bridge why it asks (why=<wake>), so the bridge can tell a person's skip from
the hourly wake. Runs photos.py's real fetch on CPython with M1's fakes, up to the request."""
import asyncio
import sys

import pytest

from test_m1_menu import Badge, _import_photos, core


async def _nothing(*a, **kw):
    return None


@pytest.mark.parametrize("wake, path", [
    ("timer", "/frame?dir=next&panel=84&badge=pf&why=timer"),
    ("b", "/frame?dir=next&panel=84&badge=pf&why=b"),
    ("a", "/frame?dir=prev&panel=84&badge=pf&why=a"),
    ("boot", "/report?id=photo-1&panel=84&badge=pf&why=boot"),
    ("reset", "/frame?dir=current&panel=84&badge=pf&why=reset"),
    ("menu_idle", "/frame?dir=current&panel=84&badge=pf&why=menu_idle"),
])
def test_each_wake_says_why(monkeypatch, tmp_path, wake, path):
    badge = Badge(tmp_path)
    photos = _import_photos(monkeypatch, badge, tmp_path)
    try:
        app = photos.PhotosApp()
        app.settings = {**photos.DEFAULTS, "url": "http://bridge.invalid:8765", "token": "t", "badge": "pf",
                        "gray": False}
        sent = []

        def request(url, token, method, p, *a, **kw):
            sent.append((method, p))
            raise core.BridgeError("connect", "stopped here by the test")

        monkeypatch.setattr(core, "request", request)
        monkeypatch.setattr(photos, "read_battery", lambda: None)
        monkeypatch.setattr(photos, "rtc_state", lambda: {"id": "photo-1"})
        monkeypatch.setattr(photos, "wifi_on", _nothing)
        monkeypatch.setattr(photos, "wifi_off", lambda: None)
        monkeypatch.setattr(photos, "display_idle", _nothing)
        monkeypatch.setattr(photos, "blink_fail", _nothing)
        monkeypatch.setattr(photos, "display", type("D", (), {"_framebuffer_black": None, "_framebuffer_red": None,
                                                             "supports_grayscale": False}))
        monkeypatch.setattr(app, "_remote_step", lambda *a: None)
        monkeypatch.setattr(app, "_refresh_due", lambda: False)
        monkeypatch.setattr(app, "_finish", lambda *a: None)
        asyncio.run(app._fetch_and_show(wake, core.ACTIONS[wake]))
        assert sent == [("POST" if wake == "boot" else "GET", path)]
    finally:
        sys.modules.pop("photos_app", None)

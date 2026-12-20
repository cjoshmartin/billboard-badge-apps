"""O1 in the Photos app and boot.py: the LED brightness setting, the
low-battery level, the log's new columns, boot.py's update guard (first, and
the LED feedback still working after it), and tools/install.py's version."""

import json
import os
import sys
import types
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE.parent / "badge"))
sys.path.insert(0, str(ROOT / "firmware" / "badge"))
sys.path.insert(0, str(ROOT / "tools"))
import _photos_core as core  # noqa: E402
import fwguard  # noqa: E402
from test_led_feedback import BOOT_PY, run_boot_py  # noqa: E402

B_WAKE = 1 << 16


# ---------------------------------------------------------------- LED brightness


def test_brightness_8_leaves_the_colours_as_they_are():
    for c in list(core.PRESS_COLORS.values()) + [(0, 0, 3), (8, 0, 0)]:
        assert core.scale(c) == c and core.scale(c, 8) == c


def test_brightness_scales_and_keeps_a_lit_channel_lit():
    assert core.scale((0, 6, 0), 16) == (0, 12, 0)
    assert core.scale((4, 4, 4), 1) == (1, 1, 1)  # never rounds to dark
    assert core.scale((0, 0, 3), 2) == (0, 0, 1)
    assert core.scale((8, 0, 0), 64) == (64, 0, 0)
    assert core.scale((0, 6, 0), 0) is None and core.scale(None, 8) is None


@pytest.mark.parametrize("level", [0, 1, 2, 5, 8, 13, 32, 64])
@pytest.mark.parametrize("ext1", [1 << 16, 1 << 0, 1 << 15])
def test_boot_py_uses_the_same_brightness(monkeypatch, level, ext1):
    g, calls = run_boot_py(monkeypatch, core.DEEPSLEEP_RESET, core.EXT1_WAKE, ext1,
                           files={"/data/photos_led": str(level)})
    want = core.scale(core.press_color(core.wake_kind(core.DEEPSLEEP_RESET, core.EXT1_WAKE, ext1)), level)
    if want is None:
        assert calls == [] and "BOOT_LED" not in g  # 0: the bar stays dark
    else:
        assert ("fill", want) in calls and g["BOOT_LED"][1] == want


def test_boot_py_without_the_file_or_with_junk_is_as_before(monkeypatch):
    for files in ({}, {"/data/photos_led": "bright"}):
        g, calls = run_boot_py(monkeypatch, core.DEEPSLEEP_RESET, core.EXT1_WAKE, B_WAKE, files=files)
        assert g["BOOT_LED"][1] == (0, 6, 0)


# ---------------------------------------------------------------- boot.py's guard


def test_the_guard_comes_first_and_nothing_pending_costs_one_stat(monkeypatch):
    assert BOOT_PY.read_text().startswith(fwguard.GUARD_BLOCK)
    g, calls = run_boot_py(monkeypatch, core.DEEPSLEEP_RESET, core.EXT1_WAKE, B_WAKE)
    assert g["_fw"] is None and g["_go"] is False
    assert g["BOOT_LED"][1] == (0, 6, 0)


def test_the_guard_runs_fwguard_when_an_update_is_pending_then_the_leds_still_work(monkeypatch):
    real_stat = os.stat

    def stat(path, *a, **kw):
        if path == "/upd/state.json":
            return real_stat(__file__)
        return real_stat(path, *a, **kw)

    fake = types.ModuleType("fwguard")
    fake.boot = lambda: {"wake": "b"}
    monkeypatch.setattr(os, "stat", stat)
    g, calls = run_boot_py(monkeypatch, core.DEEPSLEEP_RESET, core.EXT1_WAKE, B_WAKE,
                           modules={"fwguard": fake})
    assert g["_fw"] == {"wake": "b"}
    assert g["BOOT_LED"][1] == (0, 6, 0)


def test_a_failing_guard_never_stops_the_boot(monkeypatch, capsys):
    real_stat = os.stat
    monkeypatch.setattr(os, "stat", lambda p, *a, **kw: real_stat(__file__) if p == "/upd/state.json"
                        else real_stat(p, *a, **kw))
    fake = types.ModuleType("fwguard")

    def boom():
        raise RuntimeError("bad journal")

    fake.boot = boom
    g, calls = run_boot_py(monkeypatch, core.DEEPSLEEP_RESET, core.EXT1_WAKE, B_WAKE,
                           modules={"fwguard": fake})
    assert g["_fw"] is None and g["BOOT_LED"][1] == (0, 6, 0)
    assert "fwguard: RuntimeError('bad journal')" in capsys.readouterr().out


# ---------------------------------------------------------------- low battery level


def test_the_low_battery_level_is_a_setting():
    b = lambda pct: {"mv": 3700, "pct": pct, "usb": False}  # noqa: E731
    assert core.is_low(b(9)) and not core.is_low(b(10))  # default 10 %
    assert core.is_low(b(19), low_pct=20) and not core.is_low(b(20), low_pct=20)
    assert core.is_low(b(24), was_low=True, low_pct=20) and not core.is_low(b(25), was_low=True, low_pct=20)
    assert not core.is_low({"mv": 4800, "pct": None, "usb": True}, low_pct=50)


# ---------------------------------------------------------------- the log


def test_log_has_the_remote_columns_at_the_end():
    assert core.LOG_FIELDS[-4:] == ("remote", "rm_ms", "fw", "rm_note")
    line = core.csv_line({"remote": "same", "rm_ms": 1290, "fw": "badge-2",
                          "rm_note": "interval_s None->1800, x"})
    cols = line.rstrip("\n").split(",")
    assert cols[-4:] == ["same", "1290", "badge-2", "interval_s None->1800; x"]


def test_photos_log_reads_the_new_columns_as_text():
    import photos_log

    text = core.LOG_HEADER + core.csv_line({"time": "2026-12-21T09:00:04", "wake": "timer", "action": "next",
                                            "result": "ok", "remote": "same", "rm_ms": 1290,
                                            "fw": "badge-2", "rm_note": "fw ok badge-2 (was badge-1)"})
    r = photos_log.parse(text)[0]
    assert (r["remote"], r["rm_ms"], r["fw"], r["rm_note"]) == ("same", 1290, "badge-2",
                                                                "fw ok badge-2 (was badge-1)")


# ---------------------------------------------------------------- photos.py settings


def test_photos_defaults_cover_every_remote_setting():
    """Every setting the remote file may override has a local default (so
    taking a key out of the file brings a real value back)."""
    import ast
    import _remote

    src = (HERE.parent / "badge" / "photos.py").read_text()
    tree = ast.parse(src)
    keys = None
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "DEFAULTS" for t in node.targets):
            keys = [k.value for k in node.value.keys]
    assert keys is not None
    for k in _remote.SETTINGS + tuple(k for k in _remote.LOCAL_ONLY if k not in ("url", "token")):
        assert k in keys, k


# ---------------------------------------------------------------- tools/install.py's version


def test_install_records_a_version(monkeypatch):
    import install

    calls = []

    def git(*args):
        calls.append(args)
        if args[0] == "rev-parse":
            return "abcdef0123456789" * 2 + "abcdef01"
        if args[0] == "status":
            return ""
        if args[0] == "tag":
            return "v9\nbadge-3"
        return ""

    monkeypatch.setattr(install, "git", git)
    doc = install.version_doc()
    assert doc == {"v": 1, "ref": "badge-3", "commit": "abcdef0123456789" * 2 + "abcdef01", "dirty": False,
                   "source": "usb"}
    status = [c for c in calls if c[0] == "status"][0]
    assert "firmware/badge/boot.py" in status and "my_apps/photos/badge/_remote.py" in status
    assert not any(a.startswith("secrets") for a in status)

    monkeypatch.setattr(install, "git", lambda *a: " M x" if a[0] == "status" else git(*a))
    doc = install.version_doc()
    assert doc["ref"] == "abcdef012345-dirty" and doc["dirty"]
    json.dumps(doc)


def test_install_plan_without_secrets():
    import install

    assert not any(p in install.plan(secrets=False) for p in ("/data/photos.json", "/data/wlan_credentials.json"))
    files = install.plan(secrets=False)
    assert "/fwguard.py" in files  # USB installs the guard; builds never carry it
    assert "/apps/_remote.py" in files and "/data/certs/isrg_x1.der" in files


def test_photos_log_sums_up_the_remote_file():
    import io

    import photos_log

    rows = [{"time": "2026-12-21T0%d:00:04" % i, "wake": "timer", "action": "next", "result": "ok",
             "remote": r, "rm_ms": ms, "fw": fw, "rm_note": note}
            for i, (r, ms, fw, note) in enumerate([
                ("same", 1200, "abc123", ""), ("skip", None, "abc123", ""),
                ("changed", 1400, "abc123", "interval_s None->1800"),
                ("failed", 15000, "badge-2", "fetch: OSError(113)")])]
    rows.append(dict(rows[0], result="update badge-2", remote="same"))
    text = core.LOG_HEADER + "".join(core.csv_line(r) for r in rows)
    out = io.StringIO()
    photos_log.report(photos_log.parse(text), out=out)
    s = out.getvalue()
    assert "remote file: 4 reads (changed 1, failed 1, same 2), 1 wakes skipped it, 1.2 s each" in s
    assert "versions run, oldest first: abc123 -> badge-2 -> abc123" in s
    assert "interval_s None->1800" in s
    assert photos_log.ok(photos_log.parse(text)[-1])  # an update wake isn't a failure

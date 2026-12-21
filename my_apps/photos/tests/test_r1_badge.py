"""R1 on the badge: semver comparison, following the latest release vs a pin,
the memory of a release that rolled back, and tools/install.py's dev
versions (D-29)."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "firmware" / "badge"))
sys.path.insert(0, str(ROOT / "my_apps" / "photos" / "badge"))
sys.path.insert(0, str(ROOT / "tools"))
import _remote as R  # noqa: E402
import fwguard as G  # noqa: E402


@pytest.fixture
def fs(tmp_path, monkeypatch):
    base = tmp_path / "badge"
    base.mkdir()
    monkeypatch.setattr(G, "ROOT", str(base))
    monkeypatch.setattr(R, "_free_bytes", lambda: 2 * 1024 * 1024)
    return base


def inst(version, source="github"):
    return {"v": 1, "version": version, "ref": "v" + version, "commit": "c" * 40, "dirty": False,
            "source": source}


# ---------------------------------------------------------------- semver


@pytest.mark.parametrize("s,want", [
    ("1.2.3", (1, 2, 3, (), "")),
    ("v1.2.3", (1, 2, 3, (), "")),
    (" V0.0.1 ", (0, 0, 1, (), "")),
    ("1.0.0-test.1", (1, 0, 0, ("test", 1), "")),
    ("1.0.0-alpha-1.x", (1, 0, 0, ("alpha-1", "x"), "")),
    ("1.2.0+3.gabc1234", (1, 2, 0, (), "3.gabc1234")),
    ("1.2.0+3.gabc1234.dirty", (1, 2, 0, (), "3.gabc1234.dirty")),
    ("0.0.0+126.g6f9fbd6", (0, 0, 0, (), "126.g6f9fbd6")),
    ("1.2.0-rc.1+001", (1, 2, 0, ("rc", 1), "001")),  # build metadata may have leading zeros
])
def test_parse_version(s, want):
    assert R.parse_version(s) == want


@pytest.mark.parametrize("s", [
    None, 3, "", "latest", "1", "1.2", "1.2.3.4", "01.2.3", "1.02.3", "1.2.03", "1.2.3-", "1.2.3-01",
    "1.2.3-a..b", "1.2.3+", "1.2.3+a..b", "1.2.3-é", "1.2.3+é", "a.b.c", "-1.2.3", "1.2.3 x", "badge-2",
    "vv1.2.3", "1.2.3-a_b", "x" * 65, "١.2.3",
])
def test_not_semver(s):
    assert R.parse_version(s) is None and R.norm_version(s) is None


def test_semver_precedence():
    """semver.org 2.0.0, item 11, and build metadata ignored."""
    chain = ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-alpha.beta", "1.0.0-beta", "1.0.0-beta.2",
             "1.0.0-beta.11", "1.0.0-rc.1", "1.0.0", "1.0.1", "1.1.0", "1.9.0", "1.10.0", "2.0.0", "10.0.0"]
    for i, a in enumerate(chain):
        for j, b in enumerate(chain):
            assert R.cmp_versions(a, b) == (i > j) - (i < j), (a, b)
    assert R.cmp_versions("1.2.0+3.gabc1234", "1.2.0") == 0
    assert R.cmp_versions("1.2.0+3.gabc1234", "1.2.0+9.gdef5678.dirty") == 0
    assert R.cmp_versions("v1.2.0", "1.2.0") == 0
    assert R.cmp_versions("1.0.0-test.2", "1.0.0-test.10") == -1
    assert R.cmp_versions("1.0.0-test.1", "1.0.0") == -1
    assert R.cmp_versions("0.0.0+126.g6f9fbd6", "1.0.0-test.1") == -1
    with pytest.raises(ValueError):
        R.cmp_versions("1.2", "1.2.0")


def test_the_firmware_line():
    parse = lambda f: R.parse_doc({"v": 1, "firmware": f})  # noqa: E731
    assert parse("latest") == ({"firmware": "latest"}, [])
    assert parse(" Latest ") == ({"firmware": "latest"}, [])
    assert parse("v1.2.0") == ({"firmware": "1.2.0"}, [])
    assert parse("1.2.0-test.1") == ({"firmware": "1.2.0-test.1"}, [])
    for bad in ("1.2", "badge-2", "", 3, None, "x" * 100):
        ov, notes = parse(bad)
        assert R.fw_line(ov) is None, bad  # held, not "latest"
        assert len(notes) == 1 and "not updating" in notes[0]
    assert R.fw_line({}) == "latest" and R.fw_line(None) == "latest"
    assert R.fw_line({"firmware": "1.2.0"}) == "1.2.0"


# ---------------------------------------------------------------- follow the latest, or a pin


W = R.update_wanted


def test_follow_latest():
    assert W({}, inst("1.0.0"), {}, 0, latest=None) == (None, "no release yet")
    assert W({}, inst("1.0.0"), {}, 0, latest="1.1.0") == ("1.1.0", "update")
    assert W({"firmware": "latest"}, inst("1.0.0"), {}, 0, latest="1.1.0") == ("1.1.0", "update")
    assert W({}, inst("1.1.0"), {}, 0, latest="1.1.0") == (None, "current")
    assert W({}, inst("1.2.0"), {}, 0, latest="1.1.0") == (None, "current")  # never down by itself
    assert W({}, None, {}, 0, latest="1.0.0") == ("1.0.0", "update")  # no /version.json
    o1 = {"v": 1, "ref": "a9b69fa8da9c", "commit": "a" * 40, "dirty": False, "source": "usb"}
    assert W({}, o1, {}, 0, latest="1.0.0") == ("1.0.0", "update")  # an O1-era install
    assert W({}, inst("1.0.0-test.1"), {}, 0, latest="1.0.0-test.2") == ("1.0.0-test.2", "update")


def test_a_dev_install_is_kept_until_a_newer_release():
    dev = inst("1.2.0+3.gabc1234", "usb")
    assert W({}, dev, {}, 0, latest="1.2.0") == (None, "current")  # the same release: kept
    assert W({}, dev, {}, 0, latest="1.1.9") == (None, "current")  # older: kept
    assert W({}, dev, {}, 0, latest="1.2.1") == ("1.2.1", "update")  # newer: replaced
    first = inst("0.0.0+126.g6f9fbd6.dirty", "usb")  # before the first release
    assert W({}, first, {}, 0, latest="1.0.0") == ("1.0.0", "update")


def test_a_pin_is_exact_and_may_go_back():
    assert W({"firmware": "1.2.0"}, inst("1.2.0"), {}, 0, latest="9.0.0") == (None, "current")
    assert W({"firmware": "1.1.0"}, inst("1.2.0"), {}, 0) == ("1.1.0", "update")  # back
    assert W({"firmware": "1.3.0"}, inst("1.2.0"), {}, 0) == ("1.3.0", "update")
    # a pin means exactly that release, so a dev install of it is replaced
    assert W({"firmware": "1.2.0"}, inst("1.2.0+3.gabc1234", "usb"), {}, 0) == ("1.2.0", "update")


def test_a_bad_line_holds():
    want, why = W({"firmware": "1.2"}, inst("1.0.0"), {}, 0, latest="2.0.0")
    assert want is None and "isn't a version" in why


def test_the_other_guards_still_apply():
    low = {"usb": False, "pct": 15}
    assert W({}, inst("1.0.0"), {}, 0, latest="1.1.0", bat=low)[0] is None
    assert W({}, inst("1.0.0"), {}, 0, latest="1.1.0", bat=dict(low, usb=True))[0] == "1.1.0"
    assert W({}, inst("1.0.0"), {}, 0, latest="1.1.0", pending="trial")[0] is None
    fail = {"fw_fail": {"ref": "1.1.0", "at": 1000}}
    assert W({}, inst("1.0.0"), fail, 2000, latest="1.1.0")[0] is None
    assert W({}, inst("1.0.0"), fail, 2000, latest="1.1.0", button=True)[0] == "1.1.0"
    assert W({}, inst("1.0.0"), fail, 1000 + R.FW_RETRY_S, latest="1.1.0")[0] == "1.1.0"
    assert W({}, inst("1.0.0"), fail, 2000, latest="1.1.1")[0] == "1.1.1"  # a different one


# ---------------------------------------------------------------- a bad release doesn't loop


def test_bad_release_memory():
    bad = {"fw_bad": {"1.1.0": "latest"}}  # 1.1.0 rolled back while following latest
    want, why = W({}, inst("1.0.0"), bad, 0, latest="1.1.0")
    assert want is None and "waiting for a newer release" in why
    assert W({}, inst("1.0.0"), bad, 0, latest="1.1.1") == ("1.1.1", "update")
    # Josh pins it on purpose: a different line from the one it failed under
    assert W({"firmware": "1.1.0"}, inst("1.0.0"), bad, 0) == ("1.1.0", "update")
    # it failed under that same pin: not again until the line changes
    pinned = {"fw_bad": {"1.1.0": "1.1.0"}}
    want, why = W({"firmware": "1.1.0"}, inst("1.0.0"), pinned, 0)
    assert want is None and "change the firmware line" in why
    assert W({"firmware": "1.1.0"}, inst("1.0.0"), {"fw_bad": {"1.1.0": ""}}, 0) == ("1.1.0", "update")


def _rollback(ref, frm="1.0.0"):
    G.write_json(G.LAST, {"v": 1, "result": "rolled_back", "ref": ref, "from": {"ref": frm}, "tries": 2})


def _latest(v):
    def get(path, cap):
        if path.endswith("/latest.json"):
            return (404, b"") if v is None else (200, json.dumps({"v": 1, "version": v, "tag": "v" + v}).encode())
        return 404, b""
    return get


def test_a_rolled_back_release_is_not_tried_on_every_wake(fs):
    """1.1.0 was installed as the latest and rolled back. Every later wake
    sees latest.json still at 1.1.0: no download, no restart, a note."""
    G.write_json(R.VERSION_PATH, inst("1.0.0"))
    st = R.load_state()
    st["fw_try"] = {"version": "1.1.0", "line": "latest"}
    R.save_state(st)
    _rollback("1.1.0")
    staged = []
    for wake in range(5):
        ref, why, notes = R.firmware_step({}, 1000 + wake, getter=_latest("1.1.0"),
                                          opener=lambda p: staged.append(p))
        assert ref is None and "waiting for a newer release" in why
        assert any("waiting for a newer release" in n for n in notes)
        if wake == 0:
            assert "fw rolled_back 1.1.0 (was 1.0.0)" in notes
    assert staged == [] and R.load_state()["fw_bad"] == {"1.1.0": "latest"}
    # 1.1.1 comes out: that one is tried
    ref, why, notes = R.firmware_step({}, 2000, getter=_latest("1.1.1"))
    assert why == "failed" and "no build for '1.1.1'" in notes[-1]  # it tried: this fake has no build


def test_a_pin_that_rolled_back_waits_for_a_change_of_line(fs):
    G.write_json(R.VERSION_PATH, inst("1.0.0"))
    st = R.load_state()
    st["fw_try"] = {"version": "1.1.0", "line": "1.1.0"}
    R.save_state(st)
    _rollback("1.1.0")
    pin = {"firmware": "1.1.0"}
    for _ in range(3):
        ref, why, _n = R.firmware_step(pin, 1000, getter=_latest(None))
        assert ref is None and "change the firmware line" in why
    # Josh changes the line (back to latest, which is 1.0.0 here) ...
    ref, why, _n = R.firmware_step({}, 1000, getter=_latest("1.0.0"))
    assert why == "current" and R.load_state()["fw_bad"] == {"1.1.0": ""}
    # ... and pins it again: tried once more
    ref, why, notes = R.firmware_step(pin, 1000, getter=_latest(None))
    assert why == "failed" and "no build for '1.1.0'" in notes[-1]  # it tried: this fake has no build
    assert R.load_state()["fw_try"] == {"version": "1.1.0", "line": "1.1.0"}


def test_a_release_that_finishes_a_wake_is_forgiven(fs):
    st = R.load_state()
    st["fw_bad"] = {"1.1.0": "", "1.0.5": "latest"}
    R.save_state(st)
    G.write_json(G.LAST, {"v": 1, "result": "ok", "ref": "1.1.0", "from": {"ref": "1.0.0"}})
    R.report_last("1.1.0")
    assert R.load_state()["fw_bad"] == {"1.0.5": "latest"}


def test_bad_memory_is_bounded(fs):
    st = R.load_state()
    st["fw_bad"] = {"1.0.%d" % i: "latest" for i in range(R.BAD_MAX)}
    R.save_state(st)
    _rollback("2.0.0")
    R.report_last("latest")
    bad = R.load_state()["fw_bad"]
    assert len(bad) == R.BAD_MAX and "2.0.0" in bad and "1.0.0" not in bad


def test_latest_json(fs):
    assert R.latest_path() == "/cjoshmartin/billboard-badge-apps/refs/heads/badge-builds/latest.json"
    assert R.fetch_latest(_latest("1.2.0")) == "1.2.0"
    assert R.fetch_latest(_latest(None)) is None
    for status, body in ((500, b""), (200, b"<html>"), (200, b'{"v": 1, "version": "1.2"}'),
                         (200, b'{"v": 2, "version": "1.2.0"}'), (200, b"[]")):
        with pytest.raises(R.RemoteError):
            R.fetch_latest(lambda p, c: (status, body))


def test_firmware_step_reads_latest_only_when_following_it(fs):
    G.write_json(R.VERSION_PATH, inst("1.2.0"))
    seen = []

    def get(path, cap):
        seen.append(path)
        return _latest("1.2.0")(path, cap)

    assert R.firmware_step({}, 0, getter=get)[1] == "current" and seen == [R.latest_path()]
    seen.clear()
    assert R.firmware_step({"firmware": "1.2.0"}, 0, getter=get)[1] == "current" and seen == []
    assert R.firmware_step({}, 0, getter=get, online=False)[1] == "offline" and seen == []
    # an unreadable latest.json: noted, nothing installed
    ref, why, notes = R.firmware_step({}, 0, getter=lambda p, c: (500, b""))
    assert ref is None and why == "latest unreadable" and "HTTP 500" in notes[0]


# ---------------------------------------------------------------- tools/install.py's version


def _fake_git(describe, count="126", short="6f9fbd6", status=""):
    def git(*args):
        if args[0] == "rev-parse" and "--short=7" in args:
            return short
        if args[0] == "rev-parse":
            return short + "0" * 33
        if args[0] == "status":
            return status
        if args[0] == "describe":
            return describe
        if args[0] == "rev-list":
            return count
        return ""
    return git


@pytest.mark.parametrize("describe,status,version,ref", [
    ("v1.2.0-0-g6f9fbd6", "", "1.2.0", "v1.2.0"),
    ("v1.2.0-3-g6f9fbd6", "", "1.2.0+3.g6f9fbd6", "6f9fbd600000"),
    ("v1.2.0-3-g6f9fbd6", " M x", "1.2.0+3.g6f9fbd6.dirty", "6f9fbd600000-dirty"),
    ("v1.2.0-0-g6f9fbd6", " M x", "1.2.0+0.g6f9fbd6.dirty", "6f9fbd600000-dirty"),
    ("", "", "0.0.0+126.g6f9fbd6", "6f9fbd600000"),  # no release yet
    ("v1-0-g6f9fbd6", "", "0.0.0+126.g6f9fbd6", "6f9fbd600000"),  # not a release tag
])
def test_install_versions(monkeypatch, describe, status, version, ref):
    import install

    monkeypatch.setattr(install, "git", _fake_git(describe, status=status))
    doc = install.version_doc()
    assert doc["version"] == version and doc["ref"] == ref and doc["source"] == "usb"
    assert doc["dirty"] == bool(status)
    assert R.norm_version(doc["version"]) == doc["version"]  # the badge can read it
    json.dumps(doc)


def test_install_describe_ignores_test_tags(monkeypatch):
    import install

    calls = []
    monkeypatch.setattr(install, "git", lambda *a: calls.append(a) or "")
    install.describe()
    d = [c for c in calls if c[0] == "describe"][0]
    assert "--exclude" in d and d[d.index("--exclude") + 1] == "*-*"
    assert d[d.index("--match") + 1] == "v[0-9]*"


def test_install_status_covers_the_installed_files(monkeypatch):
    import install

    calls = []

    def git(*args):
        calls.append(args)
        return _fake_git("v1.0.0-0-gabc1234")(*args)

    monkeypatch.setattr(install, "git", git)
    install.version_doc()
    status = [c for c in calls if c[0] == "status"][0]
    assert "firmware/badge/boot.py" in status and "my_apps/photos/badge/_remote.py" in status
    assert not any(a.startswith("secrets") for a in status)


def test_this_checkout_has_a_readable_version():
    import install

    assert R.parse_version(install.version_doc()["version"]) is not None

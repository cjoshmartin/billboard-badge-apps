"""O1: remote/badge.json (parsing, precedence, how often it's read, the refresh
value, the clock) and the update download (manifest checks, staging, then
fwguard's swap and rollback). Ported from the calendar badge's C1 tests."""

import calendar
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "firmware" / "badge"))
sys.path.insert(0, str(ROOT / "my_apps" / "photos" / "badge"))
sys.path.insert(0, str(ROOT / "tools"))
import _remote as R  # noqa: E402
import fwguard as G  # noqa: E402

LOCAL = {"url": "http://192.168.1.x:8765", "token": "t", "interval_s": 3600, "awake_s": 60,
         "led_brightness": 8, "low_battery": 10, "status_label": True, "check_every": 1,
         "gray": False, "badge": "photo-frame", "stay_awake": False, "timeout_s": 20,
         "remote_branch": None, "remote_off": False}


@pytest.fixture
def fs(tmp_path, monkeypatch):
    """The badge's filesystem in a temp dir (every _remote path goes through fwguard.p)."""
    base = tmp_path / "badge"
    base.mkdir()
    monkeypatch.setattr(G, "ROOT", str(base))
    monkeypatch.setattr(R, "_free_bytes", lambda: 2 * 1024 * 1024)
    return base


# ---------------------------------------------------------------- the file


def test_the_repo_file_has_no_overrides():
    """remote/badge.json as committed: v1, at most the firmware line."""
    with open(ROOT / "remote" / "badge.json") as f:
        doc = json.load(f)
    ov, notes = R.parse_doc(doc)
    assert notes == [] and set(ov) <= {"firmware"}
    assert R.effective(LOCAL, ov) == LOCAL


def test_the_readme_lists_every_key():
    text = (ROOT / "remote" / "README.md").read_text()
    for k in R.KEYS:
        assert '`"%s"`' % k in text, k


def test_parse_everything():
    ov, notes = R.parse_doc({"v": 1, "interval_s": 1800, "awake_s": 120, "led_brightness": 16,
                             "low_battery": 15, "status_label": False, "check_every": 3,
                             "refresh": 3, "firmware": " badge-2 "})
    assert notes == []
    assert ov == {"interval_s": 1800, "awake_s": 120, "led_brightness": 16, "low_battery": 15,
                  "status_label": False, "check_every": 3, "refresh": "3", "firmware": "badge-2"}


@pytest.mark.parametrize("doc", [None, [], "x", {"v": 2, "interval_s": 600}, {"interval_s": 600},
                                 {"v": "1"}, {"v": True}])
def test_whole_file_ignored(doc):
    ov, notes = R.parse_doc(doc)
    assert ov is None and notes


@pytest.mark.parametrize("key,val", [
    ("interval_s", 60), ("interval_s", 86401), ("interval_s", "3600"), ("interval_s", 3600.0),
    ("interval_s", True), ("interval_s", None),
    ("awake_s", 5), ("awake_s", 601), ("awake_s", "60"),
    ("led_brightness", -1), ("led_brightness", 65), ("led_brightness", 8.5), ("led_brightness", False),
    ("low_battery", 4), ("low_battery", 51), ("low_battery", "10"), ("low_battery", True), ("low_battery", 9.5),
    ("status_label", 1), ("status_label", "false"), ("status_label", None),
    ("check_every", 0), ("check_every", 25), ("check_every", "3"),
    ("refresh", ""), ("refresh", None), ("refresh", [1]), ("refresh", "x" * 41), ("refresh", True),
    ("firmware", ""), ("firmware", "../x"), ("firmware", "a b"), ("firmware", "/x"), ("firmware", 3),
    ("firmware", "x" * 65), ("firmware", "tag;rm"), ("firmware", "-x"), ("firmware", "badge-é"),
])
def test_bad_values_are_ignored_with_a_note(key, val):
    good = {"awake_s": 90} if key != "awake_s" else {"interval_s": 1800}
    ov, notes = R.parse_doc(dict({"v": 1, key: val}, **good))
    assert ov == R.parse_doc(dict({"v": 1}, **good))[0]  # the bad key is as if it weren't there
    assert len(notes) == 1 and key in notes[0]


def test_unknown_and_local_only_keys_are_ignored():
    """The secrets and the bridge never come from the public file, under any name."""
    doc = {"v": 1, "url": "http://evil", "token": "x", "badge": "y", "gray": True, "stay_awake": True,
           "timeout_s": 1, "remote_branch": "x", "remote_off": True, "ssid": "x", "interval_s": 600}
    ov, notes = R.parse_doc(doc)
    assert ov == {"interval_s": 600} and len(notes) == len(doc) - 2
    cfg = R.effective(LOCAL, dict(ov, url="http://evil", token="x", stay_awake=True))  # even if it got in
    for k in R.LOCAL_ONLY:
        assert cfg[k] == LOCAL[k]


# ---------------------------------------------------------------- precedence


def test_remote_wins_while_the_key_is_there_and_local_comes_back():
    ov, _ = R.parse_doc({"v": 1, "interval_s": 1800, "led_brightness": 0, "status_label": False,
                         "low_battery": 20, "awake_s": 30, "check_every": 6, "refresh": 1,
                         "firmware": "badge-1"})
    cfg = R.effective(LOCAL, ov)
    assert (cfg["interval_s"], cfg["led_brightness"], cfg["status_label"], cfg["low_battery"],
            cfg["awake_s"], cfg["check_every"]) == (1800, 0, False, 20, 30, 6)
    assert "refresh" not in cfg and "firmware" not in cfg
    assert LOCAL["interval_s"] == 3600  # not changed in place
    ov, _ = R.parse_doc({"v": 1})
    assert R.effective(LOCAL, ov) == LOCAL  # keys removed: the badge's own settings


def test_a_local_change_shows_again_when_the_key_goes():
    local = dict(LOCAL, interval_s=7200)  # say /data/photos.json changed over USB
    assert R.effective(local, {"interval_s": 1800})["interval_s"] == 1800
    assert R.effective(local, {})["interval_s"] == 7200


def test_how_often_it_reads_the_file():
    due = R.check_due
    for wake in ("b", "boot", "reset", "power_on", "menu", "button", "menu_minus"):
        assert due(wake, 0, 3), wake  # a person caused it: always
    assert [due("timer", n, 3) for n in range(4)] == [False, False, True, True]
    assert due("timer", 0, 1) and due("timer", 0, None) and due("timer", 0, "x")
    assert not due("a", 0, 3)


# ---------------------------------------------------------------- fetching the file


def getter(status, body):
    calls = []

    def get(path, cap):
        calls.append(path)
        if isinstance(body, BaseException):
            raise body
        return status, body if isinstance(body, bytes) else json.dumps(body).encode()

    get.calls = calls
    return get


def test_check_notes_changes_and_caches(fs):
    g = getter(200, {"v": 1, "interval_s": 1800})
    r = R.check(LOCAL, getter=g)
    assert r["did"] == "changed" and r["ov"] == {"interval_s": 1800}
    assert r["notes"] == ["interval_s None->1800"]
    assert g.calls == ["/cjoshmartin/billboard-badge-apps/refs/heads/main/remote/badge.json"]
    assert R.check(LOCAL, getter=g)["did"] == "same"
    r = R.check(LOCAL, getter=getter(200, {"v": 1}))
    assert r["did"] == "changed" and r["ov"] == {}
    assert isinstance(r["ms"], int)


@pytest.mark.parametrize("status,body,did", [
    (404, b"", "missing"), (500, b"", "http_500"), (200, b"{nope", "bad_json"),
    (200, {"v": 9, "interval_s": 600}, "ignored"), (200, OSError("no route"), "failed"),
    (200, MemoryError(), "failed"), (200, R.RemoteError("TLS: didn't verify"), "failed"),
])
def test_a_bad_or_unreachable_file_keeps_the_last_good_one(fs, status, body, did):
    R._write_json(R.CACHE_PATH, {"v": 1, "ov": {"interval_s": 1800}})
    r = R.check(LOCAL, getter=getter(status, body))
    assert r["did"] == did and r["ov"] == {"interval_s": 1800}


def test_branch_switch_and_off(fs):
    g = getter(200, {"v": 1})
    R.check(dict(LOCAL, remote_branch="cjoshmartin/photo-ota"), getter=g)
    assert g.calls == ["/cjoshmartin/billboard-badge-apps/refs/heads/cjoshmartin/photo-ota/remote/badge.json"]
    assert R.check(dict(LOCAL, remote_off=True), getter=g)["did"] == "off" and len(g.calls) == 1


def test_refresh_value_runs_once(fs):
    assert not R.refresh_due({})
    assert R.refresh_due({"refresh": "1"})
    assert R.mark_refreshed({"refresh": "1"})
    assert not R.refresh_due({"refresh": "1"}) and not R.mark_refreshed({"refresh": "1"})
    assert R.refresh_due({"refresh": "2"})
    assert not R.refresh_due({})  # the key taken out: nothing


# ---------------------------------------------------------------- the clock


def test_ntp_parse():
    t = 1797800000  # 2026-12-21
    pkt = bytearray(48)
    pkt[0] = 0x24  # version 4, mode 4 (server)
    pkt[1] = 2
    pkt[40:44] = (t + R._NTP_DELTA).to_bytes(4, "big")
    assert R.ntp_parse(bytes(pkt)) == t
    for bad in (bytes(10), bytes(48)):
        with pytest.raises(OSError):
            R.ntp_parse(bad)
    old = bytearray(pkt)
    old[40:44] = (1600000000 + R._NTP_DELTA).to_bytes(4, "big")
    with pytest.raises(OSError):
        R.ntp_parse(bytes(old))


@pytest.mark.parametrize("t", [0, 951782400, 1797800000, 1709164800, 4102444799, 1767225600 - 1])
def test_utc_tuple(t):
    assert R.utc_tuple(t) == tuple(time.gmtime(t)[:6])
    assert calendar.timegm(R.utc_tuple(t) + (0, 0, 0)) == t


def test_when_it_asks_ntp():
    now = 1797800000
    assert R.clock_needs_ntp(False, now, now)  # RTC never set: after a power loss or RESET
    assert R.clock_needs_ntp(True, now, None)  # nothing has set it since this update
    assert not R.clock_needs_ntp(True, now, now - 3600)  # the bridge set it an hour ago
    assert R.clock_needs_ntp(True, now, now - R.CLOCK_MAX_AGE_S - 1)  # away from home a while
    assert R.clock_needs_ntp(True, now, now + 600)  # the clock went backwards


# ---------------------------------------------------------------- firmware: deciding


INST = {"v": 1, "ref": "badge-1", "commit": "0123456789abcdef0123456789abcdef01234567", "dirty": False}


def test_matches():
    assert R.matches("badge-1", INST)
    assert R.matches("0123456", INST) and R.matches("0123456789ABCDEF", INST)
    assert not R.matches("012345", INST)  # too short to be a sha
    assert not R.matches("badge-2", INST) and not R.matches("badge-1", None)
    assert not R.matches("0123456", dict(INST, dirty=True))


def test_update_wanted():
    w = R.update_wanted
    assert w({}, INST, None, {}, 0) == (None, "no firmware line")
    assert w({"firmware": "badge-1"}, INST, None, {}, 0) == (None, "current")
    assert w({"firmware": "badge-2"}, INST, None, {}, 0) == ("badge-2", "update")
    assert w({"firmware": "badge-2"}, None, None, {}, 0) == ("badge-2", "update")  # no version.json
    assert w({"firmware": "badge-2"}, INST, None, {}, 0, pending="trial")[0] is None
    rb = {"result": "rolled_back", "ref": "badge-2"}
    assert w({"firmware": "badge-2"}, INST, rb, {}, 0)[0] is None
    assert w({"firmware": "badge-3"}, INST, rb, {}, 0)[0] == "badge-3"  # a new line: try it
    fail = {"fw_fail": {"ref": "badge-2", "at": 1000}}
    assert w({"firmware": "badge-2"}, INST, None, fail, 2000)[0] is None
    assert w({"firmware": "badge-2"}, INST, None, fail, 2000, button=True)[0] == "badge-2"
    assert w({"firmware": "badge-2"}, INST, None, fail, 1000 + R.FW_RETRY_S)[0] == "badge-2"
    low = {"usb": False, "pct": 15}
    assert w({"firmware": "badge-2"}, INST, None, {}, 0, bat=low)[0] is None
    assert w({"firmware": "badge-2"}, INST, None, {}, 0, bat=dict(low, usb=True))[0] == "badge-2"


def test_report_last_notes_each_result_once(fs):
    assert R.report_last() == (None, None)
    G.write_json(G.LAST, {"v": 1, "result": "rolled_back", "ref": "badge-2", "from": {"ref": "badge-1"}})
    last, note = R.report_last()
    assert last["result"] == "rolled_back" and note == "fw rolled_back badge-2 (was badge-1)"
    assert R.report_last()[1] is None


# ---------------------------------------------------------------- firmware: a build, staged


@pytest.fixture
def build(tmp_path):
    """A real build of this checkout (tools/make_manifest.py), as raw files."""
    import make_manifest

    out = tmp_path / "out"
    man = make_manifest.build("o1-test-x", str(out), commit="f" * 40)
    d = out / "builds" / "o1-test-x"
    return man, (d / "manifest.json").read_bytes(), (d / "bundle.bin").read_bytes()


class FakeResp:
    def __init__(self, status, data, chunk=1500, length=None):
        self.status, self.data, self.length, self.chunk, self.closed = status, data, length, chunk, False

    def read(self, n):
        n = min(n, self.chunk)
        out, self.data = self.data[:n], self.data[n:]
        return out

    def close(self):
        self.closed = True


def _stage(man_bytes, bundle, ref="o1-test-x", **kw):
    get = lambda path, cap: (200, man_bytes) if path.endswith("/manifest.json") else (404, b"")  # noqa: E731
    opener = lambda path: FakeResp(200, bundle)  # noqa: E731
    feeds = []
    R.stage(ref, INST, feed=lambda: feeds.append(1), carry={"wake": "timer"}, getter=get,
            opener=opener, **kw)
    return feeds


def test_stage_a_real_build(build, fs):
    man, mb, bundle = build
    assert R.build_path("o1-test-x", "manifest.json") == \
        "/cjoshmartin/billboard-badge-apps/refs/heads/badge-builds/builds/o1-test-x/manifest.json"
    feeds = _stage(mb, bundle)
    st = G.read_json(G.STATE)
    assert st["phase"] == "staged" and st["ref"] == "o1-test-x" and st["commit"] == "f" * 40
    assert set(st["units"]) == {"/apps", "/boot.py", "/data/certs", "/data/fonts", "/data/rendered_luts.py",
                                "/data/schedule.csv", "/lib", "/main.py", "/version.json"}
    assert st["from"] == {"ref": "badge-1", "commit": INST["commit"]} and st["carry"] == {"wake": "timer"}
    for e in man["files"]:
        with open(str(fs) + "/upd/new" + e["path"], "rb") as f:
            assert hashlib.sha256(f.read()).hexdigest() == e["sha256"]
    for never in ("/fwguard.py", "/data/photos.json", "/data/wlan_credentials.json", "/data/panel_config.json"):
        assert not os.path.exists(str(fs) + "/upd/new" + never), never
    assert not os.path.exists(str(fs) + "/upd/new/data/gallery")
    assert G.read_json("/upd/new/version.json")["ref"] == "o1-test-x"
    assert len(feeds) >= 3


def _corrupt_one(bundle, man, path):
    off = 0
    for e in man["files"]:
        if e["path"] == path:
            b = bytearray(bundle)
            b[off] ^= 0x20
            return bytes(b)
        off += e["size"]
    raise KeyError(path)


@pytest.mark.parametrize("break_it,msg", [
    (lambda man, mb, b: (mb, b[:-10]), "cut short"),
    (lambda man, mb, b: (mb, b + b"x"), "longer"),
    (lambda man, mb, b: (mb, _corrupt_one(b, man, "/apps/_remote.py")), "sha256 of /apps/_remote.py"),
    (lambda man, mb, b: (mb.replace(b'"ref": "o1-test-x"', b'"ref": "o1-test-y"'), b), "not 'o1-test-x'"),
    (lambda man, mb, b: (b"<html>", b), "not JSON"),
])
def test_stage_refuses_a_bad_download(build, fs, break_it, msg):
    man, mb, bundle = build
    mb2, b2 = break_it(man, mb, bundle)
    with pytest.raises((R.FwError, R.RemoteError)) as e:
        _stage(mb2, b2)
    assert msg in str(e.value)
    assert G.pending() is None  # nothing staged, nothing live touched


def test_stage_checks_content_length(build, fs):
    man, mb, bundle = build
    get = lambda path, cap: (200, mb)  # noqa: E731
    with pytest.raises(R.FwError, match="the manifest says"):
        R.stage("o1-test-x", INST, getter=get, opener=lambda p: FakeResp(200, bundle, length=len(bundle) - 1))
    with pytest.raises(R.FwError, match="HTTP 404"):
        R.stage("o1-test-x", INST, getter=get, opener=lambda p: FakeResp(404, b""))
    assert G.pending() is None


def test_stage_needs_the_flash(build, fs, monkeypatch):
    man, mb, bundle = build
    monkeypatch.setattr(R, "_free_bytes", lambda: 100 * 1024)
    with pytest.raises(R.FwError, match="not enough flash"):
        _stage(mb, bundle)


def test_stage_missing_build(fs):
    with pytest.raises(R.FwError, match="no build"):
        R.stage("badge-9", INST, getter=lambda p, c: (404, b""), opener=None)


def edit_manifest(mb, fn):
    m = json.loads(mb)
    fn(m)
    return json.dumps(m).encode()


def _add(path):
    return lambda m: m["files"].append({"path": path, "size": 0, "sha256": "0" * 64})


@pytest.mark.parametrize("fn,msg", [
    (_add("/data/photos.json"), "may replace"),
    (_add("/data/wlan_credentials.json"), "may replace"),
    (_add("/data/panel_config.json"), "may replace"),
    (_add("/fwguard.py"), "may replace"),
    (_add("/apps/../data/photos.json"), "may replace"),
    (_add("/data/gallery/001.png"), "may replace"),
    (lambda m: m["files"].append(dict(m["files"][0])), "twice"),
    (lambda m: m["files"].__setitem__(0, dict(m["files"][0], size=-1)), "bad size"),
    (lambda m: m["files"].__setitem__(0, dict(m["files"][0], sha256="zz")), "bad sha256"),
    (lambda m: m.__setitem__("files", [f for f in m["files"] if f["path"] != "/main.py"]), "main.py missing"),
    (lambda m: m.__setitem__("files", [f for f in m["files"] if f["path"] != "/apps/_remote.py"]),
     "_remote.py missing"),
    (lambda m: m["bundle"].__setitem__("size", 1), "bundle size"),
    (lambda m: m.__setitem__("v", 2), "not v1"),
])
def test_check_manifest(build, fn, msg):
    _, mb, _ = build
    with pytest.raises(R.FwError, match=msg):
        R.check_manifest(json.loads(edit_manifest(mb, fn)), "o1-test-x")


def test_check_boot_and_compiles():
    R.check_boot(G.GUARD_BLOCK + "print(1)\n")
    with pytest.raises(R.FwError):
        R.check_boot("import machine\n" + G.GUARD_BLOCK)
    R.check_compiles("main.py", "x = 1\n")
    with pytest.raises(R.FwError, match="compile"):
        R.check_compiles("main.py", "def (:\n")


def _copy_tree(tmp_path):
    """A copy of the repo's badge files to build from."""
    import shutil

    src = tmp_path / "src"
    for d in ("firmware/badge", "my_apps", "tools"):
        shutil.copytree(ROOT / d, src / d, ignore=shutil.ignore_patterns("__pycache__", "tests"))
    return src


def test_stage_refuses_a_boot_py_without_the_guard(tmp_path, fs):
    import make_manifest

    src = _copy_tree(tmp_path)
    (src / "firmware/badge/boot.py").write_text("print('no guard')\n")
    out = tmp_path / "out"
    make_manifest.build("o1-test-x", str(out), root=str(src), commit="e" * 40)
    d = out / "builds" / "o1-test-x"
    with pytest.raises(make_manifest.BuildError, match="GUARD_BLOCK"):
        make_manifest.check(str(d))
    with pytest.raises(R.FwError, match="guard"):
        _stage((d / "manifest.json").read_bytes(), (d / "bundle.bin").read_bytes())
    assert G.pending() is None


def test_stage_refuses_a_main_py_that_doesnt_compile(tmp_path, fs):
    import make_manifest

    src = _copy_tree(tmp_path)
    (src / "firmware/badge/main.py").write_text("def (:\n")
    out = tmp_path / "out"
    make_manifest.build("o1-test-x", str(out), root=str(src), commit="e" * 40)
    d = out / "builds" / "o1-test-x"
    with pytest.raises(R.FwError, match="main.py doesn't compile"):
        _stage((d / "manifest.json").read_bytes(), (d / "bundle.bin").read_bytes())
    assert G.pending() is None


def test_firmware_step_stages_or_notes_why_not(build, fs):
    man, mb, bundle = build
    G.write_json(R.VERSION_PATH, INST)
    get = lambda path, cap: (200, mb) if path.endswith("/manifest.json") else (404, b"")  # noqa: E731
    ref, why, notes = R.firmware_step({"firmware": "badge-1"}, 1000, getter=get)
    assert (ref, why, notes) == (None, "current", [])
    # a failed download: noted, retried a day later (or at a button wake)
    ref, why, notes = R.firmware_step({"firmware": "o1-test-x"}, 1000, getter=get,
                                      opener=lambda p: FakeResp(200, bundle[:-1]))
    assert ref is None and why == "failed" and "cut short" in notes[0]
    assert R.load_state()["fw_fail"]["ref"] == "o1-test-x"
    ref, why, notes = R.firmware_step({"firmware": "o1-test-x"}, 2000, getter=get)
    assert ref is None and "retry later" in why and "retry later" in notes[0]
    ref, why, notes = R.firmware_step({"firmware": "o1-test-x"}, 2000, button=True, getter=get,
                                      opener=lambda p: FakeResp(200, bundle), carry={"wake": "b"})
    assert (ref, why) == ("o1-test-x", "staged") and "fw_fail" not in R.load_state()
    assert G.read_json(G.STATE)["carry"] == {"wake": "b"}


def test_a_staged_build_swaps_in_and_rolls_back(build, fs):
    """End to end on the host: stage a real build over a fake 'old' badge,
    swap, two failed trial wakes, roll back."""
    man, mb, bundle = build
    old = {"/main.py": "old", "/boot.py": G.GUARD_BLOCK + "old", "/apps/photos.py": "old photos",
           "/version.json": json.dumps(INST), "/data/photos.json": "{}", "/data/wlan_credentials.json": "[]",
           "/fwguard.py": "the guard"}
    for path, text in old.items():
        full = str(fs) + path
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(text)
    _stage(mb, bundle)
    resets = []
    G.boot(reset=lambda: resets.append(1), arm=lambda: None)
    assert G.read_json("/version.json")["ref"] == "o1-test-x"
    assert G.boot(reset=lambda: resets.append(1), arm=lambda: None) == {"wake": "timer"}
    G.boot(reset=lambda: resets.append(1), arm=lambda: None)
    G.boot(reset=lambda: resets.append(1), arm=lambda: None)
    assert len(resets) == 2
    assert G.read_json("/version.json")["ref"] == "badge-1"
    with open(str(fs) + "/main.py") as f:
        assert f.read() == "old"
    assert not os.path.exists(str(fs) + "/data/fonts")  # added by the update, gone again
    for path in ("/data/photos.json", "/data/wlan_credentials.json", "/fwguard.py"):
        with open(str(fs) + path) as f:
            assert f.read() == old[path]
    assert G.read_json(G.LAST)["result"] == "rolled_back"
    # and the badge won't try that build again until the line changes
    last, note = R.report_last()
    assert "rolled_back" in note
    assert R.update_wanted({"firmware": "o1-test-x"}, R.installed(), last, R.load_state(), 0)[0] is None


def test_no_tuple_startswith_in_badge_code():
    """MicroPython's str.startswith takes no tuple (the calendar's C1 hit this)."""
    import re

    for p in (ROOT / "my_apps/photos/badge/_remote.py", ROOT / "firmware/badge/fwguard.py",
              ROOT / "my_apps/photos/badge/photos.py"):
        assert not re.search(r"\.(starts|ends)with\(\(", p.read_text()), p

"""The update guard (O1): finish a swap, count trial wakes, roll back.

Ported from the calendar badge's fwguard.py (its phase C1). boot.py's first
block imports this only when /upd/state.json exists, so a normal wake costs
one os.stat(). **It is never replaced by a remote update**
(apps/_remote.py refuses a build that contains it; only tools/install.py,
over USB, installs it), so a broken new version can't take the rollback
with it.

An update, start to finish (docs/phases/O1-ota-updates.md):

  1. apps/_remote.py downloads the build into /upd/new/, checks every sha256,
     then writes /upd/state.json {"phase": "staged", ...} and resets.
  2. boot() here: phase "staged"/"swap" -> move each unit (a directory such
     as /lib, or a file such as /main.py) live -> /upd/prev/, then
     /upd/new/ -> live; phase "trial"; reset, so the new boot.py runs.
  3. Each boot in "trial" counts a try and arms a watchdog (a new boot.py or
     main.py that dies at the REPL, or a wake that hangs, is reset and
     counted). The Photos app calls confirm() when a wake finishes:
     /upd/state.json goes away, done. It then keeps feeding the watchdog
     (feed()) until the next deep sleep, which stops it.
  4. A boot that finds MAX_FAILED tries already used rolls back: live ->
     /upd/bad/, /upd/prev/ -> live, then reset into the old version.
     /upd/last.json records what happened; apps/_remote.py logs it and
     remembers the version as bad (only a newer release, or a new pin to it,
     is tried; R1). The journal stays as
     "done" for one more boot, so the old version's first wake carries on as
     the wake that rolled back (a timer wake stays a timer wake).

Every step is one rename, and each unit's step can tell from what exists
whether it's done, so a power cut at any point is finished on the next boot.

Pure enough for the host tests: every path goes through ROOT, and CUT makes
the n-th filesystem change raise PowerCut (my_apps/photos/tests/test_o1_fwguard.py).
"""

import json
import os

ROOT = ""  # host tests point this at a temp dir
UPD = "/upd"
STATE = UPD + "/state.json"
LAST = UPD + "/last.json"
NEW = UPD + "/new"
PREV = UPD + "/prev"
BAD = UPD + "/bad"
SKIP_MAIN = "/data/dev_skip_main"  # tools/badge.py's reset for a clean REPL: not a real wake
SETTINGS = "/data/photos.json"  # "stay_awake": true -> no watchdog (development)

MAX_FAILED = 2  # wakes in a row that may fail to finish before a rollback
TRIAL_WDT_MS = 300000  # a trial wake must finish within this (a wake takes ~50 s, ~110 s with a press)

# What an update may replace. Directories are swapped whole (so files a new
# version drops go too). /data's runtime files (settings, Wi-Fi, logs, the
# cached frame, panel_config.json's counter) are never touched, nor the stock
# art in /data/gallery and /data/graphics (USB only: 2.3 MB).
DIR_UNITS = ("/lib", "/apps", "/data/fonts", "/data/certs")
FILE_UNITS = ("/main.py", "/boot.py", "/version.json", "/data/rendered_luts.py", "/data/schedule.csv")
NEVER = ("/fwguard.py",)

# boot.py must start with exactly this (apps/_remote.py checks a new build's boot.py).
GUARD_BLOCK = """# O1 update guard: keep these lines first (apps/_remote.py checks for them).
_fw = None
try:
    import os
    try:
        os.stat("/upd/state.json")
        _go = True
    except OSError:
        _go = False
    if _go:
        import fwguard
        _fw = fwguard.boot()
except Exception as _e:
    print("fwguard:", repr(_e))
"""

WDT = None  # the trial's watchdog, once armed (feed() keeps it quiet after confirm())


class PowerCut(Exception):
    """Host tests: the simulated power cut."""


CUT = None  # host tests: raise PowerCut at the n-th filesystem change
_ops = 0


def _op():
    global _ops
    _ops += 1
    if CUT is not None and _ops >= CUT:
        raise PowerCut(_ops)


# ---------------------------------------------------------------- files


def p(path):
    return ROOT + path


def exists(path):
    try:
        os.stat(p(path))
        return True
    except OSError:
        return False


def isdir(path):
    try:
        return os.stat(p(path))[0] & 0x4000 != 0
    except OSError:
        return False


def makedirs(path):
    parts = [x for x in path.split("/") if x]
    cur = ""
    for x in parts:
        cur += "/" + x
        if not exists(cur):
            _op()
            os.mkdir(p(cur))


def rmtree(path):
    if not exists(path):
        return
    if isdir(path):
        for name in os.listdir(p(path)):
            rmtree(path + "/" + name)
        _op()
        os.rmdir(p(path))
    else:
        _op()
        os.remove(p(path))


def rename(a, b):
    makedirs(b[:b.rfind("/")])
    _op()
    os.rename(p(a), p(b))


def read_json(path):
    try:
        with open(p(path)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_json(path, doc):
    """Atomic: a temp file, then one rename."""
    makedirs(path[:path.rfind("/")])
    tmp = path + ".tmp"
    _op()
    with open(p(tmp), "w") as f:
        json.dump(doc, f)
    try:
        _op()
        os.rename(p(tmp), p(path))
    except OSError:
        os.remove(p(path))  # a filesystem that won't rename over a file
        os.rename(p(tmp), p(path))


def remove(path):
    if exists(path):
        _op()
        os.remove(p(path))


def unit_of(path):
    """The unit a file path belongs to, or None if updates may not touch it."""
    if not isinstance(path, str) or not path.startswith("/") or "//" in path or "/./" in path \
            or "/../" in path or path.endswith("/..") or path.endswith("/.") or "\\" in path:
        return None
    if path in NEVER:
        return None
    for d in DIR_UNITS:
        if path.startswith(d + "/") and len(path) > len(d) + 1:
            return d
    return path if path in FILE_UNITS else None


# ---------------------------------------------------------------- swap and rollback


def swap_unit(u):
    """live -> prev, new -> live. Safe to run again after a cut at any point."""
    new, prev = NEW + u, PREV + u
    if not exists(new):
        return  # done (or nothing staged for it)
    if exists(u):
        if exists(prev):
            rmtree(prev)  # can't be the old version: that moves out of `u` first
        rename(u, prev)
    rename(new, u)


def restore_unit(u, fresh):
    """The reverse: live -> bad, prev -> live. `fresh`: the update added this
    unit (there's no previous one), so it's just moved out."""
    prev, bad = PREV + u, BAD + u
    if fresh:
        if exists(u):
            if exists(bad):
                rmtree(bad)
            rename(u, bad)
        return
    if not exists(prev):
        return  # restored already
    if exists(u):
        if exists(bad):
            rmtree(bad)
        rename(u, bad)
    rename(prev, u)


def _log(event, **kw):
    print("fwguard:", event, kw)


# machine.reset_cause() / wake_reason() and the ext1 status register, as
# apps/_photos_core.wake_kind() reads them (repeated here: this file must not
# depend on anything an update replaces)
_EXT1_STATUS_REG = 0x600080E4


def this_wake():
    """{"wake": ...} for the boot running now: "timer", "b", "boot",
    "menu_minus", or None (anything else: the app decides as usual)."""
    try:
        import machine

        if machine.reset_cause() != machine.DEEPSLEEP_RESET:
            return None
        wr = machine.wake_reason()
        if wr == machine.TIMER_WAKE:
            return {"wake": "timer"}
        if wr == machine.EXT1_WAKE:
            s = machine.mem32[_EXT1_STATUS_REG]
            for bit, name in ((16, "b"), (0, "boot"), (15, "menu_minus")):
                if s & (1 << bit):
                    return {"wake": name}
        return None
    except Exception:
        return None


def _reset():
    import machine

    machine.reset()


def _stay_awake():
    d = read_json(SETTINGS)
    return bool(isinstance(d, dict) and d.get("stay_awake"))


def _arm_watchdog():
    global WDT
    try:
        import machine

        WDT = machine.WDT(timeout=TRIAL_WDT_MS)
    except Exception as e:
        print("fwguard: no watchdog", repr(e))


def feed():
    """Keep the trial's watchdog quiet (after confirm(); harmless otherwise)."""
    if WDT is not None:
        try:
            WDT.feed()
        except Exception:
            pass


def boot(reset=None, arm=None):
    """boot.py's hook. Returns {"wake": ...} to carry the wake that started
    the update into the new version's first boot, or None. May reset."""
    reset = reset or _reset
    arm = arm or _arm_watchdog
    st = read_json(STATE)
    if not isinstance(st, dict) or not isinstance(st.get("units"), list):
        if exists(STATE):
            # unreadable journal: keep it for a person, but don't act on it
            _log("state unreadable: left as state.bad")
            rename(STATE, UPD + "/state.bad")
        return None
    phase = st.get("phase")
    if phase in ("staged", "swap"):
        if phase == "staged":
            # which units are new (nothing to put back on a rollback): decided
            # once, before anything moves
            st["fresh"] = [u for u in st["units"] if not exists(u)]
            st["phase"] = "swap"
            write_json(STATE, st)
        for u in st["units"]:
            swap_unit(u)
        st["phase"] = "trial"
        st["tries"] = 0
        write_json(STATE, st)
        rmtree(NEW)  # only empty folders are left in it
        write_json(LAST, {"v": 1, "result": "installed", "ref": st.get("ref"), "commit": st.get("commit"),
                          "from": st.get("from")})
        _log("installed: restarting into it", ref=st.get("ref"), units=len(st["units"]))
        reset()
        return None
    if phase == "trial":
        if exists(SKIP_MAIN):
            # tools/badge.py's reset: it stops main.py at once, so don't count
            # it. Stock main.py never deletes the flag, so it's used up here
            # (a stale one excuses one boot, no more).
            remove(SKIP_MAIN)
            return None
        tries = st.get("tries") or 0
        if tries >= MAX_FAILED:
            st["phase"] = "rollback"
            st["carry"] = this_wake()  # the old version's first boot carries on as this wake
            write_json(STATE, st)
            return _rollback(st, reset)
        st["tries"] = tries + 1
        carry = st.pop("carry", None)
        write_json(STATE, st)
        if not _stay_awake():
            arm()
        return carry
    if phase == "rollback":
        return _rollback(st, reset)
    if phase == "done":  # the first boot after a rollback
        remove(STATE)
        return st.get("carry")
    _log("unknown phase: left as state.bad", phase=phase)
    rename(STATE, UPD + "/state.bad")
    return None


def _rollback(st, reset):
    fresh = st.get("fresh") or []
    for u in reversed(st["units"]):
        restore_unit(u, u in fresh)
    write_json(LAST, {"v": 1, "result": "rolled_back", "ref": st.get("ref"), "commit": st.get("commit"),
                      "from": st.get("from"), "tries": st.get("tries")})
    write_json(STATE, {"v": 1, "phase": "done", "units": [], "carry": st.get("carry")})
    rmtree(BAD)
    rmtree(PREV)  # only empty folders are left in it
    _log("rolled back: the new version didn't finish %d wakes" % MAX_FAILED, ref=st.get("ref"),
         back_to=(st.get("from") or {}).get("ref"))
    reset()
    return None


def confirm():
    """The app: this wake finished. In a trial, the new version is kept.
    Returns the ref confirmed, or None (nothing pending)."""
    st = read_json(STATE)
    if not isinstance(st, dict) or st.get("phase") != "trial":
        return None
    write_json(LAST, {"v": 1, "result": "ok", "ref": st.get("ref"), "commit": st.get("commit"),
                      "from": st.get("from"), "tries": st.get("tries")})
    remove(STATE)
    return st.get("ref")


def pending():
    """The journal's phase, or None."""
    st = read_json(STATE)
    return st.get("phase") if isinstance(st, dict) else ("unreadable" if exists(STATE) else None)

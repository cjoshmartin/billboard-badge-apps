#!/usr/bin/env python3
"""Read the Photos app's log off the badge: wakes, failures and a battery estimate.

The Photos app writes one line per fetch to /data/photos_log.csv
(my_apps/photos/README.md, "The log"). This copies it off the badge and prints:

    time                 wake    action   result      mv    pct  usb  awake s  refresh s
    2026-12-21T09:00:04  timer   next     ok          3987  76   0    45.1     34.8

then the wakes and failures, missed hourly wakes, and how long a charge lasts:

* from the voltage curve: the % drop per day over the on-battery lines (needs
  half a day and a 1 % drop), and
* from the datasheets: the measured awake time per wake at an assumed current,
  plus the board's sleep current (no current meter, as for the calendar).

    BADGE_WHO=<id> tools/photos_log.py           # waits for the badge's port, reads, resets it
    tools/photos_log.py --file photos_log.csv     # a copy saved earlier (no badge)

USB serial is only there while the badge is awake. Plug it in and press
User B (or wait for the hourly wake): this waits up to --wait seconds for the
port, interrupts that wake straight away (before the panel refresh starts) to
read the file, saves a copy under ~/.cache/badge-photos/logs/, and resets the
badge, which shows the current photo again and sleeps 60 s later.
"""

import argparse
import csv
import datetime as dt
import io
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "my_apps" / "photos" / "badge"))
import _photos_core as core  # noqa: E402

REMOTE = "/data/photos_log.csv"
SAVE_DIR = Path.home() / ".cache" / "badge-photos" / "logs"

# Datasheet assumptions (no meter). The sleep figure is the calendar badge's
# (same board): ESP32-S3 deep sleep ~8-10 uA, AP2112K LDO ~55 uA, the 10 k/10 k
# battery divider ~185 uA, protection board and charger ~4 uA.
CAPACITY_MAH = 1800  # Novacell 505060P
USABLE_PCT = 90  # 100 % down to the app's 10 % "Charge me"
AWAKE_MA = 110  # Wi-Fi join and download, then the CPU waiting out a ~35 s refresh
AWAKE_MA_RANGE = (80, 150)  # the calendar plan's range, same board
SLEEP_UA = 255
LEDS_IDLE_MA = (2, 8)  # 8 x WS2812B on the unswitched 3.3 V rail, if they idle at 0.25-1 mA each
AFTER_PICTURE_S = 1.5  # picture done -> asleep: cache write, log, sleep (A1 measured ~45 s vs 43.5 s)
WINDOW_S = 60  # awake window after a button wake (awake_s)


def parse(text):
    """CSV text -> list of dicts with ints where the field is a number and a datetime in "t"."""
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        if not r.get("time"):
            continue
        out = {}
        for k in core.LOG_FIELDS:
            v = (r.get(k) or "").strip()
            if k in ("time", "wake", "action", "result", "photo", "next", "remote", "fw", "rm_note"):
                out[k] = v
            elif v == "":
                out[k] = None
            else:
                try:
                    out[k] = int(v)
                except ValueError:
                    out[k] = None
        try:
            t = dt.datetime.fromisoformat(out["time"])
            out["t"] = t if t.year >= 2024 else None  # 2000-01-01: the clock wasn't set yet
        except ValueError:
            out["t"] = None
        rows.append(out)
    return rows


def ok(r):
    """A good wake: a frame shown, a Menu - wake into the app menu (no fetch, by
    design), a menu press while Photos ran (M1: "menu GPIO15 down 120 ms"), or
    a wake that installed an update (O1: it restarts, and the new version shows
    the frame)."""
    res = r["result"]
    return res.startswith("ok") or res == "menu" or res.startswith("menu ") or res.startswith("update ")


def on_battery(r):
    return r.get("usb") == 0 and r.get("mv") is not None


def last_battery_run(rows):
    """The newest run of consecutive on-battery lines: the latest stint off USB.

    Older stints (or test lines with a faked low reading) don't mix into it."""
    run = []
    for r in rows:
        if on_battery(r):
            run.append(r)
        elif run and r.get("usb") == 1:
            run = []
    return run


def awake_s(r):
    """Wake -> picture done (uptime_ms counts from boot), plus the bit after it."""
    if r.get("uptime_ms") is None:
        return None
    return r["uptime_ms"] / 1000 + AFTER_PICTURE_S


def median(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else None


def missed_wakes(rows, interval_s):
    """Gaps between consecutive wakes longer than 1.5 intervals: (from, to, hours).

    Any wake counts, not just timer ones: every sleep sets the timer afresh, so
    after a button wake the next timer wake is an interval after that one."""
    timed = [r for r in rows if r["t"]]
    out = []
    for a, b in zip(timed, timed[1:]):
        gap = (b["t"] - a["t"]).total_seconds()
        if gap > 1.5 * interval_s:
            out.append((a, b, gap / 3600))
    return out


def voltage_estimate(rows, low_pct=10):
    """From the on-battery lines: % per day and days per charge, or None."""
    bw = [r for r in last_battery_run(rows) if r["t"] and r.get("pct") is not None]
    if len(bw) < 2:
        return None
    first, last = bw[0], bw[-1]
    days = (last["t"] - first["t"]).total_seconds() / 86400
    est = {"n": len(bw), "from": first, "to": last, "days": days,
           "pct_drop": first["pct"] - last["pct"], "mv_drop": first["mv"] - last["mv"]}
    if days >= 0.5 and est["pct_drop"] >= 1:
        rate = est["pct_drop"] / days
        est["pct_per_day"] = rate
        est["days_left"] = max(0, last["pct"] - low_pct) / rate
        est["days_full"] = (100 - low_pct) / rate
    return est


def datasheet_estimate(timer_awake_s, wakes_per_day=24, awake_ma=AWAKE_MA, sleep_ua=SLEEP_UA,
                       leds_ma=0.0):
    """mAh a day and days per charge for the hourly wake alone (no button presses)."""
    awake_h = wakes_per_day * timer_awake_s / 3600
    asleep_h = 24 - awake_h
    mah = awake_h * awake_ma + asleep_h * (sleep_ua / 1000 + leds_ma)
    usable = CAPACITY_MAH * USABLE_PCT / 100
    return {"mah_day": mah, "awake_mah": awake_h * awake_ma, "days": usable / mah}


def fmt(v, spec="%s"):
    return "" if v is None else spec % v


def remote_summary(rows, p):
    """O1: how the remote file went (remote/badge.json), and the versions run."""
    read = [r for r in rows if r.get("remote") and r["remote"] not in ("skip", "none")]
    if not read and not any(r.get("fw") for r in rows):
        return
    p("")
    kinds = {}
    for r in read:
        kinds[r["remote"]] = kinds.get(r["remote"], 0) + 1
    ms = [r["rm_ms"] for r in read if r.get("rm_ms") is not None and r["remote"] in ("same", "changed")]
    p("remote file: %d reads (%s), %d wakes skipped it%s" % (
        len(read), ", ".join("%s %d" % kv for kv in sorted(kinds.items())) or "none",
        sum(1 for r in rows if r.get("remote") == "skip"),
        ", %.1f s each (median of %d)" % (median(ms) / 1000, len(ms)) if ms else ""))
    versions = []
    for r in rows:
        if r.get("fw") and (not versions or versions[-1] != r["fw"]):
            versions.append(r["fw"])
    if versions:
        p("versions run, oldest first: " + " -> ".join(versions[-6:]))
    notes = [r for r in rows if r.get("rm_note")]
    for r in notes[-5:]:
        p("  %s %s: %s" % (r["time"], r["wake"], r["rm_note"][:100]))


def report(rows, interval_s=3600, last=None, out=None):
    out = out or sys.stdout
    p = lambda *a: print(*a, file=out)  # noqa: E731
    shown = rows[-last:] if last else rows
    p("%-19s  %-10s %-8s %-28s %5s %4s %3s %8s %9s" % (
        "time", "wake", "action", "result", "mv", "pct", "usb", "awake s", "refresh s"))
    for r in shown:
        p("%-19s  %-10s %-8s %-28s %5s %4s %3s %8s %9s" % (
            r["time"], r["wake"], r["action"], r["result"][:28], fmt(r.get("mv")), fmt(r.get("pct")),
            fmt(r.get("usb")), fmt(awake_s(r), "%.1f"), fmt(r.get("refresh_ms") and r["refresh_ms"] / 1000, "%.1f")))
    p("")
    p("%d lines in the log (%d shown)" % (len(rows), len(shown)))

    kinds = {}
    for r in rows:
        kinds.setdefault(r["wake"], [0, 0])[0 if ok(r) else 1] += 1
    p("wakes: " + ", ".join("%s %d ok%s" % (k, v[0], ", %d failed" % v[1] if v[1] else "")
                            for k, v in sorted(kinds.items())))
    fails = [r for r in rows if not ok(r)]
    if fails:
        p("failures (%d), newest last:" % len(fails))
        for r in fails[-8:]:
            p("  %s %s %s: %s" % (r["time"], r["wake"], r["action"], r["result"]))
    else:
        p("failures: none")

    remote_summary(rows, p)

    batt = last_battery_run(rows)
    batt_timer = [r for r in batt if r["wake"] == "timer"]
    p("")
    p("on battery (the latest stint off USB): %d lines, %d timer wakes (%d ok)" % (
        len(batt), len(batt_timer), sum(1 for r in batt_timer if ok(r))))
    gaps = missed_wakes(batt, interval_s)
    if not batt:
        p("  no lines on battery yet: nothing to check for missed wakes")
    elif gaps:
        for a, b, h in gaps:
            p("  missed: no wake between %s and %s (%.1f h)" % (a["time"], b["time"], h))
    else:
        p("  no missed hourly wakes (no gap over %.1f h between wakes)" % (1.5 * interval_s / 3600))

    timer_awake = [awake_s(r) for r in (batt_timer or [r for r in rows if r["wake"] == "timer"])
                   if ok(r) and awake_s(r)]
    m = median(timer_awake)
    if m:
        p("timer wake, awake: median %.1f s, max %.1f s (n=%d)" % (m, max(timer_awake), len(timer_awake)))

    p("")
    est = voltage_estimate(rows)
    if est is None:
        p("battery, from the voltage: fewer than 2 lines on battery: no estimate yet")
    else:
        p("battery, from the voltage: %d lines over %.2f days: %d -> %d %% (%d -> %d mV)" % (
            est["n"], est["days"], est["from"]["pct"], est["to"]["pct"], est["from"]["mv"], est["to"]["mv"]))
        if "pct_per_day" in est:
            p("  %.1f %% a day: a full charge lasts about %.0f days (100 -> 10 %%); %.0f days left now"
              % (est["pct_per_day"], est["days_full"], est["days_left"]))
        else:
            p("  too short or no drop yet for a rate (needs half a day and a 1 % drop)")

    if m:
        mid = datasheet_estimate(m)
        lo = datasheet_estimate(m, awake_ma=AWAKE_MA_RANGE[1])
        hi = datasheet_estimate(m, awake_ma=AWAKE_MA_RANGE[0])
        p("battery, from the datasheets: 24 wakes x %.0f s at ~%d mA (%d to %d) = %.0f mAh, + %d uA asleep"
          " = %.0f mAh a day -> about %.0f days (%.0f to %.0f) on %d mAh down to 10 %%" % (
              m, AWAKE_MA, AWAKE_MA_RANGE[0], AWAKE_MA_RANGE[1], mid["awake_mah"], SLEEP_UA, mid["mah_day"],
              mid["days"], lo["days"], hi["days"], CAPACITY_MAH))
        leds = [datasheet_estimate(m, leds_ma=x)["days"] for x in LEDS_IDLE_MA]
        p("  if the 8 LEDs idle at %d to %d mA in sleep: about %.0f to %.0f days" % (
            LEDS_IDLE_MA[0], LEDS_IDLE_MA[1], leds[1], leds[0]))
        press = (m + WINDOW_S) * AWAKE_MA / 3600
        p("  each button press from sleep adds ~%.0f s awake (~%.1f mAh)" % (m + WINDOW_S, press))
    return rows


def fetch_from_badge(who, wait_s, reset=True):
    import badge

    if not who:
        sys.exit("say who you are: --who <name> or BADGE_WHO=<name>")
    held = (badge.read_lock() or {}).get("who") == who
    ok_, msg = badge.take_lock(who, min(badge.MAX_LOCK_MIN, int(wait_s / 60) + 10), "tools/photos_log.py", wait_s=60)
    if not ok_:
        sys.exit("The badge is in use by another tool: " + msg)
    try:
        print("waiting up to %d s for the badge's port (press User B to wake it)..." % wait_s, file=sys.stderr)
        badge.wait_port(wait_s, settle_s=0.3)
        with badge.Board() as b:
            b.enter_raw()  # Ctrl-C: stops this wake before its refresh starts
            text = b.fs_read(REMOTE).decode(errors="replace")
            if reset:
                b.exec_no_follow("import machine\nmachine.reset()\n")
    finally:
        if not held:
            badge.release_lock(who)
    SAVE_DIR.mkdir(parents=True, exist_ok=True)
    path = SAVE_DIR / ("photos_log-%s.csv" % time.strftime("%Y%m%d-%H%M%S"))
    path.write_text(text)
    print("saved a copy to %s" % path, file=sys.stderr)
    return text


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--who", default=os.environ.get("BADGE_WHO"), help="your lock name (or BADGE_WHO)")
    ap.add_argument("--file", help="read a saved copy of photos_log.csv instead of the badge")
    ap.add_argument("--wait", type=float, default=3900, help="seconds to wait for the badge's port")
    ap.add_argument("--interval", type=int, default=3600, help="the timer interval, for missed wakes")
    ap.add_argument("--last", type=int, help="show only the newest N lines")
    ap.add_argument("--no-reset", action="store_true", help="leave the badge at the REPL")
    a = ap.parse_args(argv)
    if a.file:
        text = Path(a.file).read_text()
    else:
        text = fetch_from_badge(a.who, a.wait, reset=not a.no_reset)
    report(parse(text), a.interval, a.last)
    return 0


if __name__ == "__main__":
    sys.exit(main())

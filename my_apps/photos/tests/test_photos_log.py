"""tools/photos_log.py on a synthetic /data/photos_log.csv (I1): parsing, failures,
missed hourly wakes and both battery estimates."""

import datetime as dt
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "my_apps" / "photos" / "badge"))
import _photos_core as core  # noqa: E402
import photos_log  # noqa: E402

T0 = dt.datetime(2026, 12, 21, 9, 0, 0)


def line(t, wake="timer", action="next", result="ok", mv=4000, usb=0, uptime=43500, refresh=34800):
    pct = None if usb else core.pct_from_mv(mv)
    return core.csv_line({"time": core.fmt_iso(t.timetuple()), "wake": wake, "action": action, "result": result,
                          "photo": "p", "mixed": False, "mv": mv, "pct": pct, "usb": usb, "start_ms": 5000,
                          "uptime_ms": uptime, "refresh_ms": refresh, "fails": 0})


def log(lines):
    return ",".join(core.LOG_FIELDS) + "\n" + "".join(lines)


def day_on_battery(hours=24, mv0=4150, mv_per_h=3, skip=()):
    out = [line(T0 - dt.timedelta(hours=1), mv=4820, usb=1)]  # on USB before
    for h in range(hours + 1):
        if h in skip:
            continue
        out.append(line(T0 + dt.timedelta(hours=h, seconds=h % 7), mv=mv0 - mv_per_h * h))
    return log(out)


def test_parse_types_and_unset_clock():
    rows = photos_log.parse(log([line(T0), line(dt.datetime(2000, 1, 1, 0, 0, 9), result="wifi: no network joined")]))
    assert rows[0]["mv"] == 4000 and rows[0]["usb"] == 0 and rows[0]["t"] == T0
    assert rows[1]["t"] is None and not photos_log.ok(rows[1])
    assert photos_log.awake_s(rows[0]) == 43.5 + photos_log.AFTER_PICTURE_S


def test_usb_lines_have_no_pct_and_are_not_battery():
    r, = photos_log.parse(log([line(T0, mv=4820, usb=1)]))
    assert r["pct"] is None and not photos_log.on_battery(r)


def test_missed_hourly_wakes():
    rows = photos_log.parse(day_on_battery(skip=(5, 6)))
    gaps = photos_log.missed_wakes([r for r in rows if photos_log.on_battery(r)], 3600)
    assert len(gaps) == 1 and round(gaps[0][2]) == 3
    assert photos_log.missed_wakes(photos_log.parse(day_on_battery()), 3600) == []


def test_a_button_wake_restarts_the_hour():
    """timer, B 54 min later, timer an hour after B: nothing missed."""
    rows = photos_log.parse(log([line(T0), line(T0 + dt.timedelta(minutes=54), wake="b"),
                                 line(T0 + dt.timedelta(minutes=115))]))
    assert photos_log.missed_wakes(rows, 3600) == []


def test_voltage_estimate_needs_half_a_day_and_a_drop():
    short = photos_log.parse(day_on_battery(hours=6))
    assert "pct_per_day" not in photos_log.voltage_estimate(short)
    est = photos_log.voltage_estimate(photos_log.parse(day_on_battery()))
    assert est["n"] == 25 and abs(est["days"] - 1) < 0.01
    assert est["pct_drop"] == core.pct_from_mv(4150) - core.pct_from_mv(4150 - 72)
    assert est["days_full"] == (100 - 10) / est["pct_per_day"]
    assert photos_log.voltage_estimate(photos_log.parse(log([line(T0, usb=1, mv=4820)]))) is None


def test_datasheet_estimate():
    e = photos_log.datasheet_estimate(45.0)
    # 24 x 45 s = 0.3 h at 110 mA = 33 mAh, + 23.7 h at 0.255 mA
    assert abs(e["awake_mah"] - 33.0) < 0.01
    assert abs(e["mah_day"] - (33.0 + 23.7 * 0.255)) < 0.01
    assert abs(e["days"] - 1620 / e["mah_day"]) < 0.01
    assert photos_log.datasheet_estimate(45.0, leds_ma=8)["days"] < 10


def test_report_runs_and_counts():
    text = day_on_battery(skip=(3,))
    text += line(T0 + dt.timedelta(hours=25), wake="b", result="connect: OSError(113)", uptime=9000, refresh=None)
    out = io.StringIO()
    photos_log.report(photos_log.parse(text), out=out)
    s = out.getvalue()
    assert "timer 25 ok" in s and "b 0 ok, 1 failed" in s
    assert "connect: OSError(113)" in s
    assert "missed: no wake between" in s
    assert "a full charge lasts about" in s and "from the datasheets" in s


def test_only_the_latest_stint_on_battery_counts():
    """An older faked low reading (A1's test) and a USB spell before the day on battery are left out."""
    old = [line(T0 - dt.timedelta(hours=5), wake="b", result="low_battery", mv=3650),
           line(T0 - dt.timedelta(hours=4), mv=4820, usb=1)]
    text = log(old) + day_on_battery().split("\n", 1)[1]
    rows = photos_log.parse(text)
    run = photos_log.last_battery_run(rows)
    assert len(run) == 25 and run[0]["mv"] == 4150
    est = photos_log.voltage_estimate(rows)
    assert est["from"]["mv"] == 4150 and est["pct_per_day"] > 0


def test_a_menu_wake_is_not_a_failure():
    r, = photos_log.parse(log([line(T0, wake="menu_minus", action="switcher", result="menu")]))
    assert photos_log.ok(r)

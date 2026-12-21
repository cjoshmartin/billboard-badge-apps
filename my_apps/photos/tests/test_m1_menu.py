"""M1: the badge stuck awake in the app switcher's menu.

firmware/badge/lib/app_switcher.py and my_apps/photos/badge/photos.py run on
CPython with a fake machine, clock, btree, LED bar and filesystem. Covered:
resuming at boot (and a menu button only counting as held when it reads held
for 50 ms), a menu press while an app runs (a glitch shorter than
MENU_PRESS_MS doesn't open the menu), the idle menu handing the screen back to
Photos (and only to an app that asks), and Photos' side of it."""

import asyncio
import builtins
import importlib
import json
import os
import sys
import time
import types
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
FW = ROOT / "firmware" / "badge"
sys.path.insert(0, str(HERE.parent / "badge"))
sys.path.insert(0, str(ROOT / "tools"))
import _photos_core as core  # noqa: E402

MENU_PLUS_PIN, MENU_MINUS_PIN = 15, 40  # lib/button.py's names (the silkscreen swaps them)


class Badge:
    """The fake hardware: pin levels (1 = released: the buttons are pulled up),
    a millisecond clock that only moves when told (or in time.sleep_ms), the
    LED bar's calls, and /data in a temp dir."""

    def __init__(self, tmp_path):
        self.levels = {}
        self.now = 1000
        self.leds = []
        self.data = tmp_path / "data"
        self.data.mkdir(parents=True)

    def press(self, pin):
        self.levels[pin] = 0

    def release(self, pin):
        self.levels[pin] = 1

    def tick(self, ms):
        self.now += ms


def _fake_machine(badge):
    m = types.ModuleType("machine")

    class Pin:
        IN, OUT, PULL_UP, PULL_DOWN = 1, 3, 2, 1

        def __init__(self, n, *args, **kw):
            self.n = n

        def value(self, *a):
            return badge.levels.get(self.n, 1)

        def __call__(self, *a):
            return self.value(*a)

    class Signal:
        def __init__(self, pin, invert=False):
            self.pin, self.invert = pin, invert

        def value(self):
            v = self.pin.value()
            return 1 - v if self.invert else v

    m.Pin, m.Signal = Pin, Signal
    return m


def _fake_leds(badge):
    mod = types.ModuleType("lib.led_bar")

    class Leds:
        def __getattr__(self, name):
            return lambda *a, **kw: badge.leds.append((name,) + a)

    mod.leds = Leds()
    mod.NUM_LEDS = 8
    return mod


def _fake_btree():
    mod = types.ModuleType("btree")

    class Db(dict):
        def flush(self):
            pass

        def close(self):
            pass

    mod.open = lambda f: Db()
    return mod


def install_fakes(monkeypatch, badge):
    """Everything lib/app_switcher.py needs, faked; lib/ and apps/ come from
    firmware/badge/. Undone by monkeypatch."""
    monkeypatch.syspath_prepend(str(FW))
    for name in [m for m in sys.modules if m in ("lib", "apps", "data") or m.startswith(("lib.", "apps.", "data."))]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "machine", _fake_machine(badge))
    monkeypatch.setitem(sys.modules, "btree", _fake_btree())
    monkeypatch.setitem(sys.modules, "lib.led_bar", _fake_leds(badge))
    monkeypatch.setattr(time, "ticks_ms", lambda: badge.now, raising=False)
    monkeypatch.setattr(time, "ticks_diff", lambda a, b: a - b, raising=False)
    monkeypatch.setattr(time, "ticks_add", lambda a, b: a + b, raising=False)
    monkeypatch.setattr(time, "sleep_ms", badge.tick, raising=False)
    monkeypatch.setattr(os, "ilistdir", lambda path: iter(()), raising=False)
    real_open = builtins.open

    def badge_open(path, *a, **kw):
        if isinstance(path, str) and path.startswith("/data/"):
            path = str(badge.data / path[len("/data/"):])
        return real_open(path, *a, **kw)

    monkeypatch.setattr(builtins, "open", badge_open)


def make_app_module(name, cls_name, **attrs):
    from apps.base_app import BaseApp

    mod = types.ModuleType("apps." + name)
    cls = type(cls_name, (BaseApp,), attrs)
    setattr(mod, cls_name, cls)
    return mod


def boot(monkeypatch, badge, last=None, boot_json=None, held=(), tweak=None):
    """Import lib.app_switcher as main.py does at boot, with Hello and a
    Photos stand-in installed (tweak(apps) may change them first). Returns
    the module; its .switcher is main.py's."""
    install_fakes(monkeypatch, badge)
    apps = two_apps()
    if tweak:
        tweak(apps)
    if last is not None:
        (badge.data / "last_app.json").write_text(json.dumps(last))
    if boot_json is not None:
        (badge.data / "boot.json").write_text(json.dumps(boot_json))
    for pin in held:
        badge.press(pin)
    data = types.ModuleType("data")
    data.__path__ = []
    user_apps = types.ModuleType("data.user_apps")
    for name, mod in apps.items():
        setattr(user_apps, name, mod)
    data.user_apps = user_apps
    monkeypatch.setitem(sys.modules, "data", data)
    monkeypatch.setitem(sys.modules, "data.user_apps", user_apps)
    sw = importlib.import_module("lib.app_switcher")
    return sw


def scan():
    from lib import button

    for b in (button.MenuMinus, button.MenuPlus, button.UserA, button.UserB, button.Boot):
        b.scan()


class FakePhotos:
    """Photos' side of the switcher contract (the real one is tested below)."""

    def on_menu_idle(self):
        self.idle_calls = getattr(self, "idle_calls", 0) + 1
        return True

    def on_menu_open(self, button, held_ms):
        self.opened = (button, held_ms)


def two_apps():
    hello = make_app_module("hello", "HelloApp")
    photos = make_app_module("photos", "PhotosApp", on_menu_idle=FakePhotos.on_menu_idle,
                             on_menu_open=FakePhotos.on_menu_open)
    return {"hello": hello, "photos": photos}


PHOTOS_LAST = {"module": "photos", "app": "PhotosApp"}
HELLO_LAST = {"module": "hello", "app": "HelloApp"}


# ---------------------------------------------------------------- boot


def test_reset_with_no_button_resumes_photos(monkeypatch, tmp_path):
    badge = Badge(tmp_path)
    sw = boot(monkeypatch, badge, last=PHOTOS_LAST).switcher
    assert not sw.selecting_mode
    app = sw.apps[sw.active_idx]
    assert app.name == "PhotosApp" and app.launched


def test_a_held_menu_button_gives_the_menu_on_the_last_app(monkeypatch, tmp_path):
    for pin in (MENU_PLUS_PIN, MENU_MINUS_PIN):
        badge = Badge(tmp_path / str(pin))
        sw = boot(monkeypatch, badge, last=PHOTOS_LAST, held=(pin,)).switcher
        assert sw.selecting_mode
        assert sw.apps[sw.selection_idx].name == "PhotosApp" == sw.apps[sw.active_idx].name
        assert not sw.apps[sw.active_idx].launched
        assert badge.now - 1000 >= 45  # it looked for the whole 50 ms
        # the held button doesn't also move the selection
        scan()
        sw.menu_step()
        assert sw.apps[sw.selection_idx].name == "PhotosApp"


def test_one_stray_read_at_boot_is_not_a_held_button(monkeypatch, tmp_path):
    """A menu pin that reads pressed once at boot (then released) resumes."""
    badge = Badge(tmp_path)
    reads = []

    def flaky(n):
        if n == MENU_PLUS_PIN:
            reads.append(n)
            return 0 if len(reads) <= 2 else 1  # pressed for the first two reads only
        return 1

    badge.levels = type("Flaky", (dict,), {"get": lambda self, n, d=1: flaky(n)})()
    sw = boot(monkeypatch, badge, last=PHOTOS_LAST).switcher
    assert not sw.selecting_mode and sw.apps[sw.active_idx].name == "PhotosApp"


def test_no_last_app_or_resume_off_gives_the_menu(monkeypatch, tmp_path):
    sw = boot(monkeypatch, Badge(tmp_path)).switcher
    assert sw.selecting_mode
    sw = boot(monkeypatch, Badge(tmp_path / "b"), last=PHOTOS_LAST,
              boot_json={"resume": False}).switcher
    assert sw.selecting_mode and sw.apps[sw.selection_idx].name == "PhotosApp"


def test_a_last_app_that_is_gone_gives_the_menu(monkeypatch, tmp_path):
    sw = boot(monkeypatch, Badge(tmp_path), last={"module": "gone", "app": "Gone"}).switcher
    assert sw.selecting_mode


# ---------------------------------------------------------------- a menu press while an app runs


@pytest.mark.parametrize("pin", [MENU_PLUS_PIN, MENU_MINUS_PIN])
def test_a_real_press_opens_the_menu(monkeypatch, tmp_path, pin):
    badge = Badge(tmp_path)
    sw = boot(monkeypatch, badge, last=PHOTOS_LAST).switcher
    badge.press(pin)
    for _ in range(12):  # the switcher looks every 10 ms while the finger is down
        scan()
        sw.app_step()
        badge.tick(10)
    assert sw.selecting_mode
    app = sw.apps[sw.active_idx]
    assert app.opened[0] in ("Menu +", "Menu -") and app.opened[1] >= sw_module().MENU_PRESS_MS
    # the press that opened the menu doesn't also move the selection
    sw.menu_step()
    assert sw.apps[sw.selection_idx].name == "PhotosApp"


def sw_module():
    return sys.modules["lib.app_switcher"]


@pytest.mark.parametrize("glitch_ms", [1, 5, 20])
def test_a_glitch_on_a_menu_pin_does_not_open_the_menu(monkeypatch, tmp_path, glitch_ms):
    """A pin reading low for less than MENU_PRESS_MS, even when the switcher
    happens to look in the middle of it, isn't a press."""
    badge = Badge(tmp_path)
    sw = boot(monkeypatch, badge, last=PHOTOS_LAST).switcher
    badge.press(MENU_PLUS_PIN)
    for _ in range(glitch_ms):
        scan()
        sw.app_step()  # the worst case: it looks every millisecond of the glitch
        badge.tick(1)
    badge.release(MENU_PLUS_PIN)
    for _ in range(5):
        scan()
        sw.app_step()
        badge.tick(1)
    assert not sw.selecting_mode


def test_the_old_switcher_opened_the_menu_on_a_1_ms_glitch():
    """What M1 fixed: upstream's check was MenuX.pressed(), true after a single
    scan that read the pin low."""
    old = (ROOT / "firmware" / "badge" / "lib" / "app_switcher.py").read_text()
    assert "if MenuMinus.pressed() or MenuPlus.pressed():" not in old
    assert "b.pressed_ms() >= MENU_PRESS_MS" in old


# ---------------------------------------------------------------- the idle menu


def open_menu_from_photos(monkeypatch, tmp_path):
    badge = Badge(tmp_path)
    sw = boot(monkeypatch, badge, last=PHOTOS_LAST).switcher
    sw.apps[sw.active_idx].launched = False
    badge.press(MENU_PLUS_PIN)
    scan()
    badge.tick(40)
    scan()
    sw.app_step()
    badge.release(MENU_PLUS_PIN)
    scan()
    assert sw.selecting_mode
    return badge, sw


def test_an_idle_menu_goes_back_to_photos(monkeypatch, tmp_path):
    badge, sw = open_menu_from_photos(monkeypatch, tmp_path)
    idle = sw_module().MENU_IDLE_MS
    assert 120_000 <= idle <= 300_000  # "a few minutes"
    badge.tick(idle - 1000)
    sw.menu_step()
    assert sw.selecting_mode  # not yet
    badge.tick(1000)
    sw.menu_step()
    app = sw.apps[sw.active_idx]
    assert not sw.selecting_mode and app.name == "PhotosApp" and app.launched
    assert app.idle_calls == 1
    assert ("fill", (0, 0, 0)) in badge.leds  # the menu's LEDs are off


def test_using_the_menu_restarts_its_idle_time(monkeypatch, tmp_path):
    badge, sw = open_menu_from_photos(monkeypatch, tmp_path)
    idle = sw_module().MENU_IDLE_MS
    badge.tick(idle - 1000)
    badge.press(MENU_MINUS_PIN)
    scan()
    sw.menu_step()  # moves the selection: someone is using the menu
    badge.release(MENU_MINUS_PIN)
    scan()
    badge.tick(idle - 1000)
    sw.menu_step()
    assert sw.selecting_mode
    badge.tick(1000)
    sw.menu_step()
    assert not sw.selecting_mode and sw.apps[sw.active_idx].name == "PhotosApp"
    assert sw.selection_idx == sw.active_idx


def test_an_idle_menu_from_another_app_stays(monkeypatch, tmp_path):
    """Hello doesn't ask for the screen back (no on_menu_idle): the menu stays,
    and Photos isn't started behind it."""
    badge = Badge(tmp_path)
    sw = boot(monkeypatch, badge, last=HELLO_LAST).switcher
    assert sw.apps[sw.active_idx].name == "HelloApp"
    sw.apps[sw.active_idx].launched = False
    badge.press(MENU_MINUS_PIN)
    for _ in range(5):
        scan()
        sw.app_step()
        badge.tick(10)
    badge.release(MENU_MINUS_PIN)
    scan()
    assert sw.selecting_mode
    for _ in range(4):
        badge.tick(sw_module().MENU_IDLE_MS)
        sw.menu_step()
    assert sw.selecting_mode
    assert not any(a.launched for a in sw.apps)


def test_an_app_that_says_no_keeps_the_menu(monkeypatch, tmp_path):
    badge = Badge(tmp_path)

    def say_no(apps):
        apps["photos"].PhotosApp.on_menu_idle = lambda self: False

    sw = boot(monkeypatch, badge, last=PHOTOS_LAST, held=(MENU_PLUS_PIN,), tweak=say_no).switcher
    badge.release(MENU_PLUS_PIN)
    scan()
    badge.tick(sw_module().MENU_IDLE_MS)
    sw.menu_step()
    assert sw.selecting_mode


def test_a_menu_held_at_boot_goes_back_to_photos_when_idle(monkeypatch, tmp_path):
    badge = Badge(tmp_path)
    sw = boot(monkeypatch, badge, last=PHOTOS_LAST, held=(MENU_MINUS_PIN,)).switcher
    badge.release(MENU_MINUS_PIN)
    scan()
    badge.tick(sw_module().MENU_IDLE_MS)
    sw.menu_step()
    assert not sw.selecting_mode and sw.apps[sw.active_idx].name == "PhotosApp"


def test_launching_from_the_menu_still_works(monkeypatch, tmp_path):
    badge, sw = open_menu_from_photos(monkeypatch, tmp_path)
    badge.press(MENU_MINUS_PIN)
    scan()
    sw.menu_step()
    badge.release(MENU_MINUS_PIN)
    scan()
    assert sw.apps[sw.selection_idx].name == "HelloApp"
    badge.press(39)  # User A
    scan()
    sw.menu_step()
    assert not sw.selecting_mode and sw.apps[sw.active_idx].name == "HelloApp"
    assert json.loads((badge.data / "last_app.json").read_text()) == {"module": "hello", "app": "HelloApp"}


def test_the_loop_still_runs_the_app_after_a_menu_press():
    """arun() keeps upstream's order: the menu check, then one pass of the app
    (so Photos sees selecting_mode and doesn't sleep), then the next loop."""
    src = (ROOT / "firmware" / "badge" / "lib" / "app_switcher.py").read_text()
    loop = src[src.index("    async def arun(self):"):]
    assert loop.index("self.app_step()") < loop.index("await self.apps[self.active_idx].arun()")
    assert "self.menu_step()" in loop


# ---------------------------------------------------------------- Photos' side


def test_menu_idle_redraws_and_sleeps_without_a_window():
    assert core.ACTIONS["menu_idle"] == "current"
    assert "menu_idle" not in core.INTERACTIVE  # no 60 s awake window: straight to sleep
    assert core.press_color("menu_idle") is None  # no LEDs


def _import_photos(monkeypatch, badge, tmp_path, reset_cause=1, wake_reason=0):
    """photos.py with every badge module faked (mem32 reads 0)."""
    install_fakes(monkeypatch, badge)
    machine = sys.modules["machine"]
    machine.DEEPSLEEP_RESET, machine.EXT1_WAKE, machine.PWRON_RESET = 4, 3, 1
    machine.reset_cause = lambda: reset_cause
    machine.wake_reason = lambda: wake_reason
    machine.mem32 = {}

    class Mem(dict):
        def __getitem__(self, k):
            return self.get(k, 0)

    machine.mem32 = Mem()
    machine.ADC = object

    class RTC:
        def memory(self, *a):
            return b""

    machine.RTC = RTC
    machine.Pin.__init__ = lambda self, n, *a, **kw: setattr(self, "n", n)
    esp32 = types.ModuleType("esp32")
    esp32.gpio_deep_sleep_hold = lambda *a: None
    network = types.ModuleType("network")
    epd = types.ModuleType("lib.epd")

    class Display:
        async def _blink_red_while_refreshing(self):
            pass

    epd.display = Display()
    for name, mod in (("esp32", esp32), ("network", network), ("lib.epd", epd)):
        monkeypatch.setitem(sys.modules, name, mod)
    monkeypatch.setitem(sys.modules, "apps._photos_core", core)
    import apps

    monkeypatch.setattr(apps, "_photos_core", core, raising=False)
    monkeypatch.syspath_prepend(str(tmp_path / "apps_src"))
    src = tmp_path / "apps_src" / "photos_app.py"
    src.parent.mkdir(exist_ok=True)
    src.write_text((HERE.parent / "badge" / "photos.py").read_text())
    photos = importlib.import_module("photos_app")
    monkeypatch.setattr(photos, "LOG_FILE", str(badge.data / "photos_log.csv"))
    return photos


@pytest.fixture
def photos_env(monkeypatch, tmp_path):
    badge = Badge(tmp_path)
    photos = _import_photos(monkeypatch, badge, tmp_path)
    yield badge, photos
    sys.modules.pop("photos_app", None)


def test_photos_takes_the_screen_back_and_sleeps_without_a_window(photos_env, monkeypatch):
    badge, photos = photos_env
    app = photos.PhotosApp()
    started = []
    monkeypatch.setattr(app, "_start", lambda wake, action: started.append((wake, action)))
    monkeypatch.setattr(photos, "remote_settings", lambda local: dict(local))
    assert app.on_menu_idle() is True
    app.launched = True
    app._on_launch()
    assert started == [("menu_idle", "current")]
    assert app.window_until is None  # no awake window: it sleeps once the picture is up


def test_photos_logs_a_menu_press(photos_env):
    badge, photos = photos_env
    app = photos.PhotosApp()
    app.on_menu_open("Menu +", 140)
    lines = (badge.data / "photos_log.csv").read_text().splitlines()
    assert lines[0] == core.LOG_HEADER.strip()
    row = dict(zip(core.LOG_FIELDS, lines[1].split(",")))
    assert (row["wake"], row["action"], row["result"]) == ("menu_press", "switcher", "menu GPIO15 down 140 ms")

    import photos_log

    assert photos_log.ok(photos_log.parse("\n".join(lines) + "\n")[0])  # not a failure


def test_photos_never_sleeps_in_the_menu_or_behind_another_app(photos_env, monkeypatch):
    badge, photos = photos_env
    app = photos.PhotosApp()
    other = object()
    sw = types.SimpleNamespace(selecting_mode=True, apps=[other, app], active_idx=1)
    monkeypatch.setitem(sys.modules, "lib.app_switcher", types.SimpleNamespace(switcher=sw))
    import lib

    monkeypatch.setattr(lib, "app_switcher", sys.modules["lib.app_switcher"], raising=False)

    async def no_idle():
        raise AssertionError("got as far as waiting for the display: it would sleep")

    monkeypatch.setattr(photos, "display_idle", no_idle)
    asyncio.run(app._deep_sleep())  # the menu is up: returns at once
    sw.selecting_mode, sw.active_idx = False, 0
    asyncio.run(app._deep_sleep())  # another app is active: returns at once


def test_a_menu_minus_wake_starts_the_menus_idle_time(photos_env, monkeypatch):
    badge, photos = photos_env
    app = photos.PhotosApp()
    calls = []
    sw = types.SimpleNamespace(selecting_mode=False, apps=[app], active_idx=0, selection_idx=0,
                               _menu_opened=lambda: calls.append(badge.now))
    monkeypatch.setitem(sys.modules, "lib.app_switcher", types.SimpleNamespace(switcher=sw))
    import lib

    monkeypatch.setattr(lib, "app_switcher", sys.modules["lib.app_switcher"], raising=False)
    monkeypatch.setattr(photos, "read_battery", lambda: None)
    monkeypatch.setattr(app, "_confirm", lambda row: None)
    app._open_switcher()
    assert calls == [badge.now]


def test_a_timer_wake_asks_for_the_next_photo(monkeypatch, tmp_path):
    """What the badge read at its 10:51 timer wake (reset_cause 4 =
    DEEPSLEEP_RESET, wake_reason 4 = TIMER, checked over the REPL before
    main.py's imports) makes Photos' first launch fetch dir=next and sleep
    with no awake window. The dir=current requests all morning were resets
    started by agents, not timer wakes."""
    badge = Badge(tmp_path)
    photos = _import_photos(monkeypatch, badge, tmp_path, reset_cause=4, wake_reason=4)
    try:
        assert photos.BOOT_WAKE == "timer"
        app = photos.PhotosApp()
        started = []
        monkeypatch.setattr(app, "_start", lambda wake, action: started.append((wake, action)))
        monkeypatch.setattr(photos, "remote_settings", lambda local: dict(local))
        app.launched = True
        app._on_launch()
        assert started == [("timer", "next")] and app.window_until is None
    finally:
        sys.modules.pop("photos_app", None)

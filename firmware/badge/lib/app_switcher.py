"""App Switcher"""

import asyncio as aio  # type: ignore
import json
import os
import sys
import time
import btree

from apps.base_app import BaseApp
from lib.button import MenuMinus, MenuPlus, UserA, UserB, PRESSED_READ, PRESSED_UNREAD
from lib.led_bar import leds

# MENU_TIMEOUT_MILLISECONDS = 1000


APPMOD_DENYLIST = {
    "__init__",
    "base_app",
    "template",
}

LAST_APP_FILE = "/data/last_app.json"
"""Remembers the last app launched from the menu so it can be resumed at boot"""
BOOT_CONFIG_FILE = "/data/boot.json"
"""Optional. {"resume": false} always starts in the menu"""

HELD_SAMPLES = 10
HELD_SAMPLE_MS = 5
"""A menu button counts as held at boot only if it reads pressed in every one
of HELD_SAMPLES reads, HELD_SAMPLE_MS apart (50 ms): a person holding it, not
one stray read"""
MENU_PRESS_MS = 30
"""While an app runs, a menu button opens the menu once it has been down this
long. A finger's press is longer; a glitch on the pin is shorter"""
MENU_IDLE_MS = 180_000
"""The menu, untouched this long, gives the screen back to the app it came
from if that app asks for it (an app with on_menu_idle(), like Photos, which
then sleeps: the menu keeps the badge awake and drains the battery)"""


class AppSwitcher:
    def __init__(self, initial_idx: int = 0) -> None:
        self.apps = []
        self.app_mods = []  # module name of each app, parallel to self.apps
        self.active_idx = initial_idx
        self.selecting_mode = True
        self.selection_idx = initial_idx
        self.menu_touched_ms = time.ticks_ms()

        # Discover and load apps
        app_mods = []
        for filename, _, _, _ in os.ilistdir("/apps"):  # pyright: ignore[reportAssignmentType]
            if not filename.endswith(".py") or filename.startswith("_"):
                continue
            app_modname = filename.split(".")[0]
            app_mods.append(app_modname)
        if app_mods:
            print(f"Found app mods: {app_mods}")
            with open("/data/user_apps.py", "w") as out:
                out.write(f"from apps import {', '.join(app_mods)}\n")

        import data.user_apps as apps  # pyright: ignore[reportMissingImports]
        apps_list = [app for app in dir(apps) if "__" not in app]
        print(f"App module list: {apps_list}")
        for appmod_name in apps_list:
            if appmod_name.startswith("_") or appmod_name in APPMOD_DENYLIST:
                continue
            appmod = getattr(apps, appmod_name)
            try:
                for modattr in appmod.__dict__.values():
                    # Subclasses of an app class count too. _abstract skips the
                    # shared base so only the concrete apps are constructed.
                    if not isinstance(modattr, type) or not issubclass(modattr, BaseApp):
                        continue
                    if modattr is BaseApp or modattr.__dict__.get("_abstract"):
                        continue
                    app = modattr()
                    self.apps.append(app)
                    self.app_mods.append(appmod_name)
                    print(f"Added app: {app.name}")
            except Exception as exc:
                print(f"Failed to load app module: {appmod}")
                sys.print_exception(exc)

        try:
            apps_file = open("/data/app_list", "r+b")
        except OSError:
            apps_file = open("/data/app_list", "w+b")
        # Now open a database itself
        apps_db = btree.open(apps_file)
        for idx, app in enumerate(self.apps):
            apps_db[bytes([idx])] = bytes(app.name, "UTF-8")
        apps_db.flush()
        apps_db.close()
        apps_file.close()

        self._resume_last_app()

    def _menu_held(self):
        """Is Menu+ or Menu- held down right now (every read for 50 ms)?"""
        for i in range(HELD_SAMPLES):
            if not (MenuPlus.pin.value() or MenuMinus.pin.value()):
                return False
            if i < HELD_SAMPLES - 1:
                time.sleep_ms(HELD_SAMPLE_MS)
        return True

    def _last_app_idx(self):
        """Index of the last app launched from the menu, or None."""
        try:
            with open(LAST_APP_FILE) as f:
                last = json.load(f)
        except OSError:
            return None  # nothing launched yet
        for idx, app in enumerate(self.apps):
            if self.app_mods[idx] == last["module"] and app.name == last["app"]:
                return idx
        print(f"Last app {last} not found")
        return None

    def _resume_last_app(self):
        """Start the last app launched from the menu instead of the menu.
        Hold Menu+ or Menu- during boot to get the menu instead (it starts on
        the last app). Any problem falls back to the menu."""
        try:
            idx = self._last_app_idx()
        except Exception as exc:
            print("Could not read the last app, showing menu")
            sys.print_exception(exc)
            idx = None
        if idx is not None:
            self.active_idx = idx
            self.selection_idx = idx
        if self._menu_held():
            print("Menu button held at boot, showing menu")
            # Don't let the held button also move the menu selection
            MenuMinus._pressed_state = PRESSED_READ
            MenuPlus._pressed_state = PRESSED_READ
            self._menu_opened()
            return
        try:
            try:
                with open(BOOT_CONFIG_FILE) as f:
                    if json.load(f).get("resume", True) is False:
                        self._menu_opened()
                        return
            except OSError:
                pass  # no boot config, resume is on by default
        except Exception as exc:
            print("Could not read the boot config")
            sys.print_exception(exc)
        if idx is None:
            print("No last app to resume, showing menu")
            self._menu_opened()
            return
        print(f"Resuming {self.apps[idx].name}")
        self.apps[idx].launched = True
        self.selecting_mode = False

    def _menu_opened(self):
        """The menu is on screen from now: the idle time counts from here."""
        self.selecting_mode = True
        self.menu_touched_ms = time.ticks_ms()

    def _menu_press(self):
        """While an app runs: the menu button that's been pressed down for
        MENU_PRESS_MS, or None. A press shorter than that (a glitch on the
        pin) is ignored; a longer one opens the menu once."""
        for b in (MenuMinus, MenuPlus):
            if b._pressed_state == PRESSED_UNREAD and b.pin.value() and b.pressed_ms() >= MENU_PRESS_MS:
                b.pressed()
                return b
        return None

    def _menu_idle_return(self):
        """The menu sat untouched for MENU_IDLE_MS: hand the screen back to the
        app it came from, if that app wants it (on_menu_idle() returns True)."""
        if time.ticks_diff(time.ticks_ms(), self.menu_touched_ms) < MENU_IDLE_MS:
            return False
        app = self.apps[self.active_idx]
        hook = getattr(app, "on_menu_idle", None)
        try:
            back = bool(hook and hook())
        except Exception as exc:
            print(f"{app.name}: on_menu_idle failed")
            sys.print_exception(exc)
            back = False
        self.menu_touched_ms = time.ticks_ms()  # ask again only after another MENU_IDLE_MS
        if not back:
            return False
        print(f"Menu idle for {MENU_IDLE_MS // 1000} s, back to {app.name}")
        self.selection_idx = self.active_idx
        app.launched = True
        leds.clear_sequence()
        leds.fill((0, 0, 0))
        leds.write()
        self.selecting_mode = False
        return True

    def _save_last_app(self):
        """Remember the active app. Only writes to flash when it changed."""
        last = {"module": self.app_mods[self.active_idx], "app": self.apps[self.active_idx].name}
        try:
            try:
                with open(LAST_APP_FILE) as f:
                    if json.load(f) == last:
                        return
            except (OSError, ValueError):
                pass
            with open(LAST_APP_FILE, "w") as f:
                json.dump(last, f)
        except Exception as exc:
            print("Could not save last app")
            sys.print_exception(exc)

    def menu_step(self):
        """One pass of the menu: move, launch, or (idle) go back to the app."""
        ## Display current app from all installed apps
        leds.menu_display(self.selection_idx, len(self.apps))

        if MenuPlus.pressed():
            self.menu_touched_ms = time.ticks_ms()
            self.selection_idx = (self.selection_idx + 1) % len(self.apps)
            print(
                f"Selected app {self.selection_idx}: {self.apps[self.selection_idx].name}"
            )
        if MenuMinus.pressed():
            self.menu_touched_ms = time.ticks_ms()
            self.selection_idx = (self.selection_idx - 1) % len(self.apps)
            print(
                f"Selected app {self.selection_idx}: {self.apps[self.selection_idx].name}"
            )
        if UserA.pressed() or UserB.pressed():
            print(f"Switching to {self.apps[self.selection_idx].name}")
            self.active_idx = self.selection_idx
            self.apps[self.active_idx].launched = True
            self._save_last_app()
            leds.clear_sequence()
            leds.fill((0, 0, 0))
            leds.write()
            self.selecting_mode = False
            return
        self._menu_idle_return()

    def app_step(self):
        """Before each pass of the running app: a menu press opens the menu."""
        b = self._menu_press()
        if b is None:
            return
        held = b.pressed_ms()
        self.selection_idx = self.active_idx
        self._menu_opened()
        ## Reset pressed state so that button doesn't advance menu, just enters menu state
        MenuMinus._pressed_state = PRESSED_READ
        MenuPlus._pressed_state = PRESSED_READ
        print(f"Activated app switching ({b.name}, down {held} ms)")
        hook = getattr(self.apps[self.active_idx], "on_menu_open", None)
        if hook:
            try:
                hook(b.name, held)
            except Exception as exc:
                sys.print_exception(exc)

    async def arun(self):
        while True:
            if self.selecting_mode:
                self.menu_step()
                await aio.sleep_ms(10)
            else:
                self.app_step()
                await self.apps[self.active_idx].arun()
                await aio.sleep_ms(0)
                self.apps[self.active_idx].launched = False

switcher = AppSwitcher()

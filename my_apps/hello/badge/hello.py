"""Hello: the starter app. Draws a greeting and the name of each button pressed.

Copy this folder to start a new app (see my_apps/README.md).
"""

from apps.base_app import BaseApp
from lib.button import UserA, UserB, Boot
from lib.epd import display

BUTTONS = ((UserA, "User A"), (UserB, "User B"), (Boot, "BOOT"))


class HelloApp(BaseApp):
    def __init__(self):
        super().__init__("Hello")
        self.sleep_ms = 50
        self.pressed = []

    def draw(self):
        display.clear()
        fb = display.black
        fb.text("Hello from billboard-badge-apps", 40, 40, 1)
        fb.text("Press User A, User B or BOOT. Menu +/- opens the app list.", 40, 64, 1)
        y = 104
        for name in self.pressed[-20:]:
            fb.text(name, 40, y, 1)
            y += 16
        display.red.fill_rect(0, 0, 960, 12, 1)
        display.update()

    def run(self):
        if self.launched:
            self.pressed = []
            self.draw()
            return
        hit = [name for button, name in BUTTONS if button.pressed()]
        if hit:
            self.pressed += hit
            print("Hello:", ", ".join(hit))
            self.draw()

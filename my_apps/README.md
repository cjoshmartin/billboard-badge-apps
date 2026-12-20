# Josh's apps

Each app is a folder here. `tools/install.py` copies the apps listed in [`apps.txt`](apps.txt) to the badge.

```
my_apps/<app>/
  badge/*.py    copied to /apps/ on the badge; one BaseApp subclass shows up in the switcher
                (a file starting with _ is copied too, but the switcher doesn't list it: use it for helpers)
  data/...      optional, copied to /data/
  README.md     what it does and its buttons
```

To make a new app, copy `hello/`, rename the class and its name, and add the folder name to `apps.txt`. The app API is upstream's: see `firmware/badge/apps/template.py` and `firmware/badge/apps/base_app.py`. Menu + and Menu − belong to the app switcher. Apps get User A, User B and BOOT.

| App | What it does |
|---|---|
| [hello](hello/) | Starter app: draws a greeting and the buttons you press |
| [photos](photos/) | Photo frame: a new photo from the bridge every hour, deep sleep in between. B next, A previous, BOOT report |

# Remote control for the photo badge

The badge reads **[`badge.json`](badge.json)** in this folder, on the `main` branch, when it wakes: on every hourly wake (by default; the `check_every` key below makes that every Nth), and **every time you press User B** (or BOOT, Menu −, RESET). Edit the file in the GitHub app or on github.com, commit to `main`, and the change happens at the next of those wakes. There are no extra wakes; reading the file adds about half a second to a wake, and about as much again to see whether there's a new release.

**This file is public.** Never put a password, the Wi-Fi details, the bridge's address or its token in it. Those stay on the badge (`/data/photos.json`, `/data/wlan_credentials.json`), and the badge ignores them here even if they're added.

## What you can set

Every key except `"v"` is optional. **A key in the file wins over the badge's own setting. Take the key out, and the badge's own setting is back.**

| Key | What it does | Allowed values | Example |
|---|---|---|---|
| `"v"` | The file's version. Always there. | `1` | `"v": 1` |
| `"interval_s"` | How often it wakes for a new photo, in seconds | A whole number, 300 to 86400 (5 minutes to a day). Each extra wake costs battery: 1800 (every half hour) roughly halves the battery life | `"interval_s": 7200` |
| `"awake_s"` | How long it stays awake after a button wake (so User A, previous, works) | A whole number, 10 to 600 | `"awake_s": 90` |
| `"led_brightness"` | How bright the LED bar is when you press a button | A whole number, 0 to 64. 8 is how it was built; 16 is twice as bright; 0 means the bar never lights | `"led_brightness": 16` |
| `"low_battery"` | The battery % where it shows "Charge me" and stops waking by itself | A whole number, 5 to 50 | `"low_battery": 15` |
| `"status_label"` | The small `87% · next 3:05 PM` label in a corner of every photo | `true` or `false` (no quotes) | `"status_label": false` |
| `"check_every"` | How often the hourly wake reads this file: every Nth wake. A button press always reads it | A whole number, 1 to 24 | `"check_every": 1` |
| `"refresh"` | **Redraw cleanly.** Change the value (any number or a word) and the next wake that reads this file turns the panel white first, then draws the photo, which clears any ghosting. It happens once per new value. If the bridge can't be reached, it redraws the last photo | A number or short text | `"refresh": 2` |
| `"firmware"` | **Which software version the badge runs.** Leave it out (or write `"latest"`) and the badge installs each new release by itself. A version number holds it on exactly that release, even an older one. The badge goes back to the old version by itself if a new one fails. See [RELEASING.md](RELEASING.md) | `"latest"`, or a release like `"1.2.0"` (`"v1.2.0"` works too) | `"firmware": "1.2.0"` |

### Examples

Normal (nothing overridden; the badge uses its own settings and installs each new release):

```json
{
  "v": 1
}
```

Hold the badge on release 1.2.0 (or take it back to 1.2.0):

```json
{
  "v": 1,
  "firmware": "1.2.0"
}
```

A new photo every two hours, a brighter LED bar, no label:

```json
{
  "v": 1,
  "interval_s": 7200,
  "led_brightness": 16,
  "status_label": false
}
```

Redraw the panel cleanly (change `1` to `2`, `3` … each time):

```json
{
  "v": 1,
  "refresh": 1
}
```

## When a change shows up

* At the **next wake that reads the file**: the next hourly wake by default. **Press User B to make it happen now** (you also get the next photo).
* GitHub can take up to **5 minutes** to serve a new version of the file. A press right after you commit may still see the old one.
* `low_battery` is checked before the badge goes online, so it takes effect from the wake **after** the one that read it. `interval_s` and `status_label` already apply to the photo drawn on the wake that read them.
* A new release takes about half a minute longer on that wake (download, check, restart). Releases come from merges to `main` (see [RELEASING.md](RELEASING.md)); while there's no `firmware` line, the badge checks for one on the same wakes that read this file.

## If something is wrong in the file

Nothing breaks. A key with a value the badge doesn't accept is ignored, as if it weren't there, and the badge notes it in its log. A key it doesn't know is ignored. If the whole file is broken (not valid JSON, or `"v"` isn't `1`), or GitHub can't be reached, the badge keeps the **last good file** it read. So to go back to the badge's own settings, delete the keys, not the file.

One exception: a `firmware` value that isn't `"latest"` or a version number (say `"1.2"`) holds the badge on what it runs, rather than letting it follow the latest, so a typo in a pin never installs anything. The log says so.

Common mistakes: a missing comma between lines, a comma after the last line, curly quotes (“ ”) from the phone's keyboard instead of straight ones (`"`), quotes around a number (`"7200"` is text, not a number). The GitHub editor shows JSON errors in red.

## Who can control the badge

Anyone who can commit to this repository, or merge a PR into `main`, can change these settings **and install software on the badge** (a merge that changes the badge's code makes a release, and the badge installs it). Today that's only Josh. Before you add a collaborator, know that they can do the same. The badge checks GitHub's certificate (so nobody on the network can fake the file) and the checksum of every downloaded file, but it trusts whatever is in this repository.

The badge doesn't report anything back to GitHub. Its own log (`/data/photos_log.csv`; read it with `tools/photos_log.py` over USB) has a line per wake with what it read (`remote`), how long that took (`rm_ms`), the version it runs (`fw`) and every change or problem (`rm_note`).

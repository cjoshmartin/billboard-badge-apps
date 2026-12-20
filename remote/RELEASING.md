# Releasing a software update to the photo badge

Two steps, both doable from the phone: **tag** the version, then **point the badge at the tag**. A merge to `main` on its own never changes the badge.

## 1. Tag it

On github.com (or the GitHub app's browser view): the repository → **Releases** → **Draft a new release** → **Choose a tag** → type a new tag name such as **`badge-2`** (one more than the last) → target **`main`** → **Publish release**.

Publishing the release pushes the tag, which starts the **badge-build** workflow (the **Actions** tab). It takes under a minute. When it's green, the build is on the `badge-builds` branch under `builds/badge-2/`. If it's red, don't do step 2; the badge would just note "no build" and keep running the old version.

## 2. Point the badge at it

Open [`badge.json`](badge.json) → the pencil (edit) → change the `firmware` line:

```json
  "firmware": "badge-2"
```

→ **Commit changes** to `main`.

At the next wake that reads the file (press **User B** to do it now) the badge downloads the build (about 0.3 MB), checks every file's checksum, installs it and restarts into it, then shows the next photo as usual. Allow about half a minute more than a normal wake.

## If the new version is broken

The badge goes back by itself. If the new version doesn't finish **two wakes in a row** (it crashes, hangs or can't start), the next start puts the previous version back. Its log says so (`fw rolled_back badge-2`), and it won't try that tag again until you change the `firmware` line. Fix the problem, tag **`badge-3`**, and put that in the line.

A wake that hangs is caught by a 5-minute watchdog, so a rollback takes at most three wakes: up to about two hours on the hourly timer, or a few minutes if you press User B a few times.

To go back on purpose, put the older tag in the line (for example `"firmware": "badge-1"`). The old builds stay on the `badge-builds` branch.

## Good to know

* Only these are updated: the badge's code (`/lib`, `/apps` with the stock apps and Photos, `main.py`, `boot.py`), the fonts, the certificates it uses for GitHub, and two small data files. Never touched: the MicroPython firmware itself, the Wi-Fi and bridge settings, the photo log and cache, the stock gallery art, and `fwguard.py`, the part that does the rollback (only ever changed over USB).
* A power cut at any point during an install is safe: the next start finishes the job or undoes it.
* On battery, an install waits until the battery is above 20 %. A download that fails is retried after a day, or at once with a press of User B.
* A plain commit sha works in the `firmware` line too, but there's only a build for it if someone runs the **badge-build** workflow by hand (Actions → badge-build → **Run workflow**, with the sha). Tags are simpler.
* Use a **new** tag each time. GitHub serves files with a cache of up to 5 minutes, so a tag that's moved or rebuilt can look broken for a while (the badge refuses the mismatch and tries again later; nothing breaks).
* Over USB, `tools/install.py` installs whatever the Mac has checked out and records it on the badge (`/version.json`). Install from a clean checkout of the tag the `firmware` line names; otherwise the next wake that reads the file installs that tag over it.

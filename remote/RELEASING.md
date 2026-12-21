# Releasing a software update to the photo badge

**Merge a PR with a good title.** That's all. Releases are made by themselves (D-30 in the [plan](../docs/photo-frame-plan.md)).

## What happens when you merge

When a merge to `main` changes anything that goes on the badge (its code, fonts, certificates, the apps in `my_apps/apps.txt`), the **release** workflow (the **Actions** tab) runs, in under a minute:

1. It works out the next version from the merged PR titles ([`CONTRIBUTING.md`](../CONTRIBUTING.md)):

   | PR title starts with | Version | Example |
   |---|---|---|
   | `fix:` | patch: 1.2.0 → 1.2.1 | `fix: the label covers a face` |
   | `feat:` | minor: 1.2.0 → 1.3.0 | `feat: show the version in the log` |
   | `feat!:` or `fix!:`, or a line in the PR description starting `BREAKING CHANGE:` | major: 1.2.0 → 2.0.0 | `feat!: a new settings format` |
   | anything else | patch | `Tidy the Photos app` |

   If several PRs come out in one release, the biggest wins. The very first release is **1.0.0**.
2. It builds the update onto the `badge-builds` branch (`builds/v1.3.0/`).
3. It tags **`v1.3.0`** and publishes a GitHub **Release** listing the PRs (the **Releases** page).
4. Last, it points `badge-builds/latest.json` at it.

A merge that changes only docs, the bridge, tests or tools makes no release.

The badge picks up the release at its next wake that reads [`badge.json`](badge.json): the next hourly wake, or **press User B** to do it now. It downloads the build (about 0.3 MB), checks every file's checksum, installs it and restarts into it, then shows the next photo as usual. Allow about half a minute more than a normal wake. It only ever moves **up** by itself: a newer version number, never the same or an older one.

If the release workflow goes red, nothing reaches the badge. Open the run and press **Re-run jobs**; the next merge also catches up anything a failed run missed.

## Holding the badge back, or going back

Put a version in `badge.json` (pencil → edit → **Commit changes** to `main`):

```json
{
  "v": 1,
  "firmware": "1.2.0"
}
```

The badge then runs exactly **1.2.0**, even if it's older than what it runs now, and ignores new releases. Take the line out (or write `"firmware": "latest"`) to follow the releases again. `"v1.2.0"` works too. The old builds stay on the `badge-builds` branch.

## If a new version is broken

The badge goes back by itself. If the new version doesn't finish **two wakes in a row** (it crashes, hangs or can't start), the next start puts the previous version back. Its log says so (`fw rolled_back 1.3.0`), and it remembers **1.3.0 as bad**:

* Following the latest, it **won't try 1.3.0 again**, however many wakes see it as the latest; it waits for a newer release. Fix the problem and merge the fix (`fix: …`): that's 1.3.1, and the badge tries it.
* To try 1.3.0 again anyway, pin it: `"firmware": "1.3.0"`. If it fails under that pin, it isn't tried again until the line has said something else for a wake.

A wake that hangs is caught by a 5-minute watchdog, so a rollback takes at most three wakes: up to about two hours on the hourly timer, or a few minutes if you press User B a few times.

## Good to know

* Only these are updated: the badge's code (`/lib`, `/apps` with the stock apps and Photos, `main.py`, `boot.py`), the fonts, the certificates it uses for GitHub, and two small data files. Never touched: the MicroPython firmware itself, the Wi-Fi and bridge settings, the photo log and cache, the stock gallery art, and `fwguard.py`, the part that does the rollback (only ever changed over USB).
* A power cut at any point during an install is safe: the next start finishes the job or undoes it.
* On battery, an install waits until the battery is above 20 %. A download that fails is retried after a day, or at once with a press of User B.
* GitHub serves files with a cache of up to 5 minutes, so the badge may see a release a few minutes after the workflow goes green.
* Over USB, `tools/install.py` installs whatever the Mac has checked out and records a version for it: `1.2.0` on a clean checkout of the tag `v1.2.0`, else something like `1.2.0+3.gabc1234` (3 commits after 1.2.0). Following the latest, the badge keeps such an install until a release **newer than 1.2.0** comes out. Under a pin, it puts the pinned version back at its next read. For development set `remote_off` or `remote_branch` in `/data/photos.json`.
* Test runs of the workflow (on any branch but `main`) make pre-releases named `v1.2.1-test.1`; they're for agents testing the workflow and are deleted afterwards.

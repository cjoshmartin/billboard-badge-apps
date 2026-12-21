#!/usr/bin/env python3
"""Put the stock firmware files and Josh's apps on the second badge over USB.

    .venv/bin/python tools/install.py --dry-run     # list what would change
    .venv/bin/python tools/install.py               # copy changed files, then reset
    .venv/bin/python tools/install.py --record      # first time only: remember this badge

What goes where:

* firmware/badge/**              -> /            (main.py, boot.py, lib/, stock apps/, data/)
* my_apps/<app>/badge/*.py       -> /apps/       for each app named in my_apps/apps.txt
* my_apps/<app>/data/**          -> /data/       (optional, per app)
* secrets/<name>.json            -> /data/<name>.json, for the names in SECRETS below
* /version.json                  what's installed (O1, R1):
                                 {"version", "ref", "commit", "dirty", "source": "usb"}

Only files whose sha256 differs are written. Nothing on the badge is deleted
(the factory image's /data/graphics and /data/gallery aren't in git), except
/upd/: a USB install ends any update the badge was in the middle of (O1), so
what you install is what runs, with nothing to roll back to.
Files the firmware keeps state in (CREATE_ONLY) are written only when missing.

/version.json's "version" is semver from `git describe` (R1): "1.2.0" on a
clean checkout of the release tag v1.2.0, else "1.2.0+3.gabc1234" (3 commits
after v1.2.0; ".dirty" added if the files differ from the commit), or
"0.0.0+N.g<sha>" before the first release. Semver ignores the part after
"+" when comparing, so a badge following the latest release (remote/badge.json
without a "firmware" pin) keeps a dev install until a release newer than its
base comes out; a pin replaces anything that isn't exactly that version
(remote/RELEASING.md). "ref" is the tag, or the short sha.

It refuses to touch a badge whose chip id isn't the one recorded in
tools/badges.local.json (gitignored), so the calendar badge is never written to.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import badge  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BADGES = ROOT / "tools" / "badges.local.json"
WHO = "billboard-badge-apps install"

SECRETS = ("wlan_credentials.json", "photos.json")
CREATE_ONLY = {"/data/panel_config.json", "/data/app_list", "/data/user_apps.py"}
SKIP_NAMES = {"__pycache__", ".DS_Store"}


VERSION = "/version.json"
UPD = "/upd"


def plan(secrets=True):
    """{remote path: local path} for everything that belongs on the badge.
    secrets=False: only what's in git (tools/make_manifest.py's starting point)."""
    files = {}
    fw = ROOT / "firmware" / "badge"
    for p in sorted(fw.rglob("*")):
        if p.is_file() and not (SKIP_NAMES & set(p.parts)):
            files["/" + p.relative_to(fw).as_posix()] = p
    for app in apps():
        base = ROOT / "my_apps" / app
        code = base / "badge"
        if not code.is_dir():
            sys.exit(f"my_apps/apps.txt lists {app!r}, but my_apps/{app}/badge/ doesn't exist")
        for p in sorted(code.glob("*.py")):
            files["/apps/" + p.name] = p
        data = base / "data"
        if data.is_dir():
            for p in sorted(data.rglob("*")):
                if p.is_file() and not (SKIP_NAMES & set(p.parts)):
                    files["/data/" + p.relative_to(data).as_posix()] = p
    for name in SECRETS if secrets else ():
        p = ROOT / "secrets" / name
        if p.exists():
            files["/data/" + name] = p
    return files


def git(*args):
    try:
        return subprocess.run(["git", "-C", str(ROOT)] + list(args), capture_output=True, text=True,
                              timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


RELEASE_TAG = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")


def describe():
    """(the last release tag's version or None, commits since it, short sha),
    from `git describe`; test tags (v1.2.0-test.1) don't count."""
    sha = git("rev-parse", "--short=7", "HEAD") or "unknown"
    d = git("describe", "--tags", "--long", "--abbrev=7", "--match", "v[0-9]*", "--exclude", "*-*")
    if d.count("-") >= 2:
        tag, n, g = d.rsplit("-", 2)
        if RELEASE_TAG.match(tag) and n.isdigit() and g.startswith("g"):
            return tag[1:], int(n), g[1:]
    n = git("rev-list", "--count", "HEAD")
    return None, int(n) if n.isdigit() else 0, sha


def version_doc(files=None):
    """/version.json for an install from this checkout (O1, R1): the semver
    (see the top of this file) and the release tag at HEAD if every file
    installed is as committed, else the short sha."""
    files = plan(secrets=False) if files is None else files
    commit = git("rev-parse", "HEAD")
    paths = sorted(str(p.relative_to(ROOT)) for p in files.values())
    dirty = bool(git("status", "--porcelain", "--", *paths)) if paths else False
    base, n, sha = describe()
    if base and n == 0 and not dirty:
        version, ref = base, "v" + base
    else:
        version = "%s+%d.g%s%s" % (base or "0.0.0", n, sha, ".dirty" if dirty else "")
        ref = (commit[:12] or "unknown") + ("-dirty" if dirty else "")
    return {"v": 1, "version": version, "ref": ref, "commit": commit, "dirty": dirty, "source": "usb"}


def apps():
    listing = ROOT / "my_apps" / "apps.txt"
    out = []
    for line in listing.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line)
    return out


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def chip_id(b):
    out = b.exec("import machine, binascii\nprint(binascii.hexlify(machine.unique_id()).decode())")
    return out.decode().strip().splitlines()[-1]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="list what would change, write nothing")
    ap.add_argument("--record", action="store_true", help="record the plugged-in badge as the second badge")
    ap.add_argument("--no-reset", action="store_true", help="don't reset the badge afterwards")
    args = ap.parse_args()

    # With BADGE_WHO set, install under that lock; a lock the caller already
    # holds stays held afterwards
    who = os.environ.get("BADGE_WHO") or WHO
    held = (badge.read_lock() or {}).get("who") == who
    ok, msg = badge.take_lock(who, 15, "tools/install.py", wait_s=60)
    if not ok:
        sys.exit(f"The badge is in use by another tool: {msg}")
    try:
        with badge.Board(badge.find_port()) as b:
            b.enter_raw()
            cid = chip_id(b)
            if args.record:
                BADGES.write_text(json.dumps({"second_badge": cid}, indent=2) + "\n")
                print(f"Recorded chip id {cid} as the second badge in {BADGES.relative_to(ROOT)}")
                return
            if not BADGES.exists():
                sys.exit("No badge recorded yet. Plug in the second badge and run with --record once.")
            want = json.loads(BADGES.read_text())["second_badge"]
            if cid != want:
                sys.exit(f"Refusing: this badge's chip id is {cid}, not the second badge ({want}). "
                         "Is the calendar badge plugged in?")

            files = plan()
            ver = version_doc()
            vpath = Path(tempfile.mkdtemp(prefix="install-ver-")) / "version.json"
            vpath.write_text(json.dumps(ver, sort_keys=True))
            files[VERSION] = vpath
            print(f"version {ver['version']} ({ver['ref']})" + (" (files differ from the commit)" if ver["dirty"] else ""))
            remote = b.fs_hashes(list(files) + [UPD + "/state.json"])
            pending = remote.pop(UPD + "/state.json", None) is not None
            if pending:
                print(f"{UPD}/ has an update in progress: " + ("it would be cleared" if args.dry_run
                                                               else "clearing it"))
            todo = []
            for rpath, lpath in files.items():
                have = remote.get(rpath)
                if rpath in CREATE_ONLY and have is not None:
                    continue
                if have != sha(lpath):
                    todo.append((rpath, lpath, "new" if have is None else "changed"))
            for rpath, lpath, why in todo:
                src = "(generated)" if rpath == VERSION else lpath.relative_to(ROOT)
                print(f"{why:8} {rpath}  <- {src}")
            if not args.dry_run:
                try:
                    b.fs_rm(UPD, recursive=True)  # O1: a USB install ends any remote update
                    print(f"cleared {UPD}/")
                except badge.BadgeError:
                    pass  # there was none
            if not todo and not pending:
                print("Up to date.")
                return
            if args.dry_run:
                print(f"{len(todo)} file(s) would be written (dry run).")
                return
            for rpath, lpath, _ in todo:
                b.fs_write(rpath, lpath.read_bytes())
            print(f"Wrote {len(todo)} file(s).")
            if not args.no_reset:
                b.hard_reset(wait=False)
                print("Badge reset.")
    finally:
        if not held:
            badge.release_lock(who)


if __name__ == "__main__":
    main()

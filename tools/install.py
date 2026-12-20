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

Only files whose sha256 differs are written. Nothing on the badge is deleted
(the factory image's /data/graphics and /data/gallery aren't in git).
Files the firmware keeps state in (CREATE_ONLY) are written only when missing.

It refuses to touch a badge whose chip id isn't the one recorded in
tools/badges.local.json (gitignored), so the calendar badge is never written to.
"""

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import badge  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BADGES = ROOT / "tools" / "badges.local.json"
WHO = "billboard-badge-apps install"

SECRETS = ("wlan_credentials.json", "photos.json")
CREATE_ONLY = {"/data/panel_config.json", "/data/app_list", "/data/user_apps.py"}
SKIP_NAMES = {"__pycache__", ".DS_Store"}


def plan():
    """{remote path: local path} for everything that belongs on the badge."""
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
    for name in SECRETS:
        p = ROOT / "secrets" / name
        if p.exists():
            files["/data/" + name] = p
    return files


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
            remote = b.fs_hashes(list(files))
            todo = []
            for rpath, lpath in files.items():
                have = remote.get(rpath)
                if rpath in CREATE_ONLY and have is not None:
                    continue
                if have != sha(lpath):
                    todo.append((rpath, lpath, "new" if have is None else "changed"))
            for rpath, lpath, why in todo:
                print(f"{why:8} {rpath}  <- {lpath.relative_to(ROOT)}")
            if not todo:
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

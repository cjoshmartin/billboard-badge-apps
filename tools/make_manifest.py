#!/usr/bin/env python3
"""Build an update for the badge: a manifest and one bundle (O1, R1).

    tools/make_manifest.py build --version 1.2.0 --out _build    # from this checkout
    tools/make_manifest.py check _build/builds/v1.2.0            # re-hash a build

`build` takes exactly the files tools/install.py copies from git
(firmware/badge/**, the apps in my_apps/apps.txt and their data), adds
/version.json {"version", "ref": "v<version>", "commit", "source": "github"}
and leaves out what only a
USB install may write: /fwguard.py (the rollback), the stock art in
/data/gallery and /data/graphics (2.3 MB), and the files the firmware keeps
state in (/data/panel_config.json and the other CREATE_ONLY files). Secrets
are never in it: they aren't in git. Every other path must belong to one of
fwguard.py's units, or the build fails. It writes

    <out>/builds/v<version>/manifest.json  {"v": 1, "version", "ref", "commit", "built",
                                           "bundle": {"path", "size", "sha256"},
                                           "files": [{"path", "size", "sha256"}, ...]}
    <out>/builds/v<version>/bundle.bin     every file, back to back, in manifest order

The badge (apps/_remote.py) fetches both from the badge-builds branch over
verified TLS, checks each file's sha256 while it writes /upd/new/, and only
then lets fwguard.py swap them in. The GitHub workflow
.github/workflows/release.yml runs `build` for every release
(tools/release.py) and commits builds/v<version>/ to the badge-builds branch.

badge_path() tells which repo files end up in a build: tools/release.py
makes a release only for merges that change one of them (or my_apps/apps.txt).
"""

import argparse
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import install  # noqa: E402

sys.path.insert(0, os.path.join(str(install.ROOT), "firmware", "badge"))
sys.path.insert(0, os.path.join(str(install.ROOT), "my_apps", "photos", "badge"))
import fwguard  # noqa: E402
import _remote  # noqa: E402  (the badge's own semver parsing)

MAX_BUILD = 1024 * 1024  # a sanity cap: the update set is ~0.35 MB
USB_ONLY_FILES = {"/fwguard.py"} | set(install.CREATE_ONLY)
USB_ONLY_DIRS = ("/data/gallery/", "/data/graphics/")


class BuildError(Exception):
    pass


def files_for(root=None):
    """{badge path: local path} for a build: install.py's set from git, minus
    what only a USB install writes."""
    if root is not None:
        old = install.ROOT
        install.ROOT = type(old)(root)
    try:
        local = {k: str(v) for k, v in install.plan(secrets=False).items()}
    finally:
        if root is not None:
            install.ROOT = old
    out = {}
    for path, lp in local.items():
        if path in USB_ONLY_FILES or any(path.startswith(d) for d in USB_ONLY_DIRS):
            continue
        out[path] = lp
    bad = [p for p in out if fwguard.unit_of(p) is None]
    if bad:
        raise BuildError("these paths aren't in an update unit (fwguard.py DIR_UNITS/FILE_UNITS): %s"
                         % ", ".join(sorted(bad)))
    return out


def badge_path(src, apps):
    """The badge path a repo file (posix, relative to the repo root) becomes
    in a build, or None if it isn't in one. `apps`: my_apps/apps.txt's
    names. Mirrors install.plan() and files_for() (test_r1_release.py checks)."""
    parts = src.split("/")
    if install.SKIP_NAMES & set(parts):
        return None
    out = None
    if src.startswith("firmware/badge/") and len(parts) > 2:
        out = "/" + "/".join(parts[2:])
    elif len(parts) >= 4 and parts[0] == "my_apps" and parts[1] in apps:
        if parts[2] == "badge" and len(parts) == 4 and parts[3].endswith(".py"):
            out = "/apps/" + parts[3]
        elif parts[2] == "data":
            out = "/data/" + "/".join(parts[3:])
    if out is None or out in USB_ONLY_FILES or any(out.startswith(d) for d in USB_ONLY_DIRS):
        return None
    return out


def sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()


def valid_version(v):
    """A release version: X.Y.Z or X.Y.Z-pre (no leading v, no build metadata)."""
    return bool(v) and "+" not in v and not v.startswith("v") and _remote.parse_version(v) is not None


def build(version, out, root=None, commit=None, now=None):
    """Write builds/v<version>/manifest.json and bundle.bin under `out`. Returns the manifest."""
    if not valid_version(version):
        raise BuildError("bad version %r (X.Y.Z, no v)" % version)
    ref = "v" + version
    root = root or str(install.ROOT)
    if commit is None:
        commit = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], capture_output=True,
                                text=True).stdout.strip()
    tmp = tempfile.mkdtemp(prefix="badge-build-")
    try:
        local = files_for(root)
        ver = os.path.join(tmp, "version.json")
        with open(ver, "w") as f:
            json.dump({"v": 1, "version": version, "ref": ref, "commit": commit, "dirty": False,
                       "source": "github"}, f, sort_keys=True)
        local[install.VERSION] = ver
        dest = os.path.join(out, "builds", ref)
        os.makedirs(dest, exist_ok=True)
        files, whole, total = [], hashlib.sha256(), 0
        with open(os.path.join(dest, "bundle.bin"), "wb") as bundle:
            for path in sorted(local):
                with open(local[path], "rb") as f:
                    data = f.read()
                files.append({"path": path, "size": len(data), "sha256": sha256_bytes(data)})
                bundle.write(data)
                whole.update(data)
                total += len(data)
        if total > MAX_BUILD:
            raise BuildError("build is %d bytes, over the %d cap" % (total, MAX_BUILD))
        man = {
            "v": 1, "version": version, "ref": ref, "commit": commit,
            "built": (now or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "bundle": {"path": "bundle.bin", "size": total, "sha256": whole.hexdigest()},
            "files": files,
        }
        with open(os.path.join(dest, "manifest.json"), "w") as f:
            json.dump(man, f, indent=1, sort_keys=True)
            f.write("\n")
        return man
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check(build_dir):
    """Re-hash a build directory against its manifest. Returns the manifest."""
    with open(os.path.join(build_dir, "manifest.json")) as f:
        man = json.load(f)
    with open(os.path.join(build_dir, "bundle.bin"), "rb") as f:
        data = f.read()
    if len(data) != man["bundle"]["size"] or sha256_bytes(data) != man["bundle"]["sha256"]:
        raise BuildError("bundle.bin doesn't match the manifest")
    off = 0
    texts = {}
    for e in man["files"]:
        chunk = data[off:off + e["size"]]
        if sha256_bytes(chunk) != e["sha256"]:
            raise BuildError("%s doesn't match" % e["path"])
        if fwguard.unit_of(e["path"]) is None:
            raise BuildError("%s isn't in an update unit" % e["path"])
        if e["path"] in ("/boot.py", "/main.py"):
            texts[e["path"]] = chunk.decode()
        off += e["size"]
    if off != len(data):
        raise BuildError("bundle.bin has extra bytes")
    if not texts.get("/boot.py", "").startswith(fwguard.GUARD_BLOCK):
        raise BuildError("boot.py doesn't start with fwguard.GUARD_BLOCK")
    for name, text in texts.items():
        try:
            compile(text, name, "exec")
        except SyntaxError as e:
            raise BuildError("%s doesn't compile: %s" % (name, e))
    return man


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="write builds/v<version>/manifest.json and bundle.bin")
    b.add_argument("--version", required=True, help="the release's semver, without the v")
    b.add_argument("--out", required=True)
    b.add_argument("--commit", help="default: git rev-parse HEAD")
    c = sub.add_parser("check", help="re-hash a build directory")
    c.add_argument("dir")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "build":
            man = build(args.version, args.out, commit=args.commit)
            print("built %s (%s): %d files, %d bytes" % (man["ref"], man["commit"][:12], len(man["files"]),
                                                         man["bundle"]["size"]))
        else:
            man = check(args.dir)
            print("ok: %s, %d files, %d bytes" % (man["ref"], len(man["files"]), man["bundle"]["size"]))
        return 0
    except BuildError as e:
        print("make_manifest.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

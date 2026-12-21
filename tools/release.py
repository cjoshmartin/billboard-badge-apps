#!/usr/bin/env python3
"""Plan an automatic release of the badge software (R1, D-29).

    tools/release.py plan --repo cjoshmartin/billboard-badge-apps --head <sha> \
        [--before <sha>] [--base main] [--pre test] [--notes notes.md] [--github-output $GITHUB_OUTPUT]
    tools/release.py latest --builds <badge-builds checkout> --version 1.2.0

.github/workflows/release.yml runs `plan` on every push to main. It looks at
the first-parent commits since the last release tag (vX.Y.Z), keeps those
that change a file that goes on the badge (tools/make_manifest.py's set, or
my_apps/apps.txt), and finds each one's pull request through the API
(GET /repos/{repo}/commits/{sha}/pulls), or uses the commit itself for a
direct push. No such commit: no release. Otherwise the version goes up by the
biggest bump among them, from the PR titles (Conventional Commits):

    feat!: / fix!: / any "type!:"  or a body line starting "BREAKING CHANGE"   major
    feat: ...                                                                   minor
    fix: ... and anything else                                                  patch

The first release (no vX.Y.Z tag yet) is 1.0.0, from this push's commits.
Counting from the last tag, not just this push, means a release whose run was
cancelled (two quick merges: GitHub cancels the waiting run) or failed comes
out with the next one.

`--pre test` (the workflow on any branch but main) makes throwaway test
releases instead: v<next>-test.<n>, counted from the last test tag, so a real
vX.Y.Z is never created by a test.

`latest` writes latest.json ({"v": 1, "version", "tag", "commit"}) into a
checkout of the badge-builds branch, once builds/v<version>/ is there. The
badge reads it to follow the latest release; the workflow writes it last.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import make_manifest  # noqa: E402
from make_manifest import _remote  # noqa: E402  (the badge's own semver)

ROOT = os.path.dirname(HERE)
ORDER = ("patch", "minor", "major")
TITLE = re.compile(r"^\s*([A-Za-z]+)(\([^)]*\))?(!)?:\s*\S")
BREAKING = re.compile(r"^[\s>*_#-]*BREAKING[ -]CHANGE\b", re.M)
MERGE_SUBJECT = re.compile(r"^Merge pull request #\d+ from \S+$")
ZERO = re.compile(r"^0+$")


class ReleaseError(Exception):
    pass


# ---------------------------------------------------------------- versions (pure)


def bump_of(title, body=""):
    """A PR title (and body) -> "major", "minor" or "patch"."""
    m = TITLE.match(title or "")
    if (m and m.group(3)) or BREAKING.search(body or ""):
        return "major"
    if m and m.group(1).lower() == "feat":
        return "minor"
    return "patch"


def biggest(bumps):
    return max(bumps, key=ORDER.index) if bumps else None


def bump_version(version, kind):
    """'1.2.3' + 'minor' -> '1.3.0'. None (no release yet) -> '1.0.0'."""
    if version is None:
        return "1.0.0"
    p = _remote.parse_version(version)
    if p is None or p[3] or p[4]:
        raise ReleaseError("not a release version: %r" % version)
    ma, mi, pa = p[:3]
    if kind == "major":
        return "%d.0.0" % (ma + 1)
    if kind == "minor":
        return "%d.%d.0" % (ma, mi + 1)
    return "%d.%d.%d" % (ma, mi, pa + 1)


def tag_versions(tags, pre=None):
    """Tags -> sorted versions (oldest first). pre=None: releases (vX.Y.Z
    only); pre="test": the test releases (vX.Y.Z-test.N)."""
    out = []
    for t in tags:
        if not t.startswith("v"):
            continue
        p = _remote.parse_version(t)
        if p is None or p[4]:
            continue
        if (pre is None and not p[3]) or (pre is not None and len(p[3]) == 2 and p[3][0] == pre
                                          and isinstance(p[3][1], int)):
            out.append(t[1:])
    import functools

    return sorted(out, key=functools.cmp_to_key(_remote.cmp_versions))


def next_version(tags, bump, pre=None):
    """The version this release gets."""
    real = tag_versions(tags)
    if pre is None:
        return bump_version(real[-1] if real else None, bump)
    tests = tag_versions(tags, pre)
    base = tests[-1].split("-")[0] if tests else (real[-1] if real else None)
    core = bump_version(base, bump)
    n = 1 + max([_remote.parse_version(t)[3][1] for t in tests if t.split("-")[0] == core] or [0])
    return "%s-%s.%d" % (core, pre, n)


def in_build(path, apps):
    return path == "my_apps/apps.txt" or make_manifest.badge_path(path, apps) is not None


# ---------------------------------------------------------------- git and the API


def git(*args, check=True):
    r = subprocess.run(["git", "-C", ROOT] + list(args), capture_output=True, text=True)
    if check and r.returncode:
        raise ReleaseError("git %s: %s" % (" ".join(args), r.stderr.strip()))
    return r.stdout.strip() if r.returncode == 0 else ""


def apps_at(commit):
    text = git("show", "%s:my_apps/apps.txt" % commit, check=False)
    return [ln.split("#", 1)[0].strip() for ln in text.splitlines() if ln.split("#", 1)[0].strip()]


def touches_badge(commit):
    """Does this commit (against its first parent) change what goes on the badge?"""
    parent = git("rev-parse", "--verify", "--quiet", commit + "^1", check=False)
    if parent:
        names = git("diff", "--name-only", "--no-renames", parent, commit).splitlines()
        apps = set(apps_at(commit)) | set(apps_at(parent))
    else:
        names = git("show", "--name-only", "--format=", commit).splitlines()
        apps = set(apps_at(commit))
    return any(in_build(n, apps) for n in names if n)


def commits_in_range(start, head, before=None):
    """First-parent commits to look at, oldest first: since `start` (the last
    release tag), else this push (`before`..head), else just head."""
    if start:
        return git("rev-list", "--first-parent", "--reverse", "%s..%s" % (start, head)).split()
    if before and not ZERO.match(before) and subprocess.run(
            ["git", "-C", ROOT, "merge-base", "--is-ancestor", before, head], capture_output=True).returncode == 0:
        return git("rev-list", "--first-parent", "--reverse", "%s..%s" % (before, head)).split()
    return [git("rev-parse", head)]


def gh_pulls(repo, sha):
    """GitHub's PRs for a commit (merged or not)."""
    last = None
    for i in range(3):
        r = subprocess.run(["gh", "api", "repos/%s/commits/%s/pulls" % (repo, sha)], capture_output=True,
                           text=True)
        if r.returncode == 0:
            return json.loads(r.stdout or "[]")
        last = r.stderr.strip()
        time.sleep(2 * (i + 1))
    raise ReleaseError("GitHub API: PRs for %s: %s" % (sha, last))


def git_message(sha):
    return git("log", "-1", "--format=%s", sha), git("log", "-1", "--format=%b", sha)


def change_for(sha, repo, base, pulls=gh_pulls, message=git_message):
    """[{"sha", "pr", "title", "body", "bump"}] for one commit: its merged PRs
    into `base`, or the commit itself (`message`: sha -> (subject, body))."""
    out = []
    for pr in pulls(repo, sha) or []:
        if pr.get("merged_at") and (pr.get("base") or {}).get("ref") == base:
            out.append({"sha": sha, "pr": pr["number"], "title": pr.get("title") or "",
                        "body": pr.get("body") or ""})
    if not out:
        subject, body = message(sha)
        title = subject
        if MERGE_SUBJECT.match(subject) and (body or "").strip():
            title = body.strip().splitlines()[0]  # GitHub puts the PR's title there
        out.append({"sha": sha, "pr": None, "title": title, "body": body or ""})
    for c in out:
        c["bump"] = bump_of(c["title"], c["body"])
    return out


# ---------------------------------------------------------------- the plan


def notes_for(version, prev, changes, bump):
    lines = ["Automatic release of the badge software, %s." % (
        "the first one" if prev is None else "after v%s" % prev), ""]
    seen = set()
    shown = 0
    for c in changes:
        key = c["pr"] or c["sha"]
        if key in seen:
            continue
        seen.add(key)
        if shown == 30:
            lines.append("- and more (see the commits)")
            break
        shown += 1
        ref = "#%d" % c["pr"] if c["pr"] else c["sha"][:7]
        lines.append("- %s (%s)" % (c["title"].strip() or "(no title)", ref))
    lines += ["", "Version bump: **%s**%s. The photo badge installs it at its next wake that reads "
              "`remote/badge.json`, unless that file's `\"firmware\"` line pins another version "
              "(`remote/RELEASING.md`)." % (bump, " (the first release is 1.0.0)" if prev is None else "")]
    return "\n".join(lines) + "\n"


def plan(repo, head, before=None, base="main", pre=None, tags=None, pulls=gh_pulls, commits=None,
         touches=touches_badge, message=git_message):
    """-> {"release": bool, "version", "tag", "prerelease", "bump", "latest", "notes", "changes"}.
    `latest`: what latest.json should name after this run ("" if nothing)."""
    tags = git("tag", "-l", "v*").split() if tags is None else tags
    real = tag_versions(tags)
    tests = tag_versions(tags, pre) if pre else []
    last = (tests or real or [None])[-1]
    start = "v" + last if last else None
    if commits is None:
        commits = commits_in_range(start, head, before)
    changes = []
    for sha in commits:
        if touches(sha):
            changes.extend(change_for(sha, repo, base, pulls, message))
    out = {"release": bool(changes), "version": "", "tag": "", "prerelease": bool(pre), "bump": "",
           "latest": last or "", "notes": "", "changes": changes}
    if not changes:
        return out
    bump = biggest([c["bump"] for c in changes])
    version = next_version(tags, bump, pre)
    if "v" + version in tags:
        raise ReleaseError("tag v%s exists already" % version)
    out.update(version=version, tag="v" + version, bump=bump, latest=version,
               notes=notes_for(version, last, changes, bump))
    return out


def write_latest(builds, version):
    """Point <builds>/latest.json at a version whose build is there.
    -> True if the file changed."""
    man_path = os.path.join(builds, "builds", "v" + version, "manifest.json")
    if not os.path.exists(man_path):
        raise ReleaseError("no build at builds/v%s: not pointing latest.json at it" % version)
    with open(man_path) as f:
        man = json.load(f)
    doc = {"v": 1, "version": version, "tag": "v" + version, "commit": man.get("commit")}
    path = os.path.join(builds, "latest.json")
    try:
        with open(path) as f:
            if json.load(f) == doc:
                return False
    except (OSError, ValueError):
        pass
    with open(path, "w") as f:
        json.dump(doc, f, indent=1, sort_keys=True)
        f.write("\n")
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="decide whether this push makes a release, and its version")
    p.add_argument("--repo", required=True)
    p.add_argument("--head", required=True)
    p.add_argument("--before", help="the push's previous head (used before the first release)")
    p.add_argument("--base", default="main", help="the branch PRs merge into")
    p.add_argument("--pre", help="make a test release: v<next>-<pre>.<n>")
    p.add_argument("--notes", help="write the release notes here")
    p.add_argument("--github-output", help="append key=value lines here")
    lt = sub.add_parser("latest", help="write latest.json in a badge-builds checkout")
    lt.add_argument("--builds", required=True)
    lt.add_argument("--version", required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "latest":
            print("changed" if write_latest(args.builds, args.version) else "same")
            return 0
        r = plan(args.repo, args.head, args.before, args.base, args.pre)
        for c in r["changes"]:
            print("%s %-5s %s %s" % (c["sha"][:7], c["bump"], "#%d" % c["pr"] if c["pr"] else "-", c["title"]))
        print("release: %s" % ("v%s (%s)" % (r["version"], r["bump"]) if r["release"]
                               else "none (nothing that goes on the badge changed)"))
        if args.notes and r["release"]:
            with open(args.notes, "w") as f:
                f.write(r["notes"])
        if args.github_output:
            with open(args.github_output, "a") as f:
                for k in ("release", "version", "tag", "prerelease", "bump", "latest"):
                    v = r[k]
                    f.write("%s=%s\n" % (k, str(v).lower() if isinstance(v, bool) else v))
        return 0
    except ReleaseError as e:
        print("release.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

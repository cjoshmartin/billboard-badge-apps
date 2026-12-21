"""R1: tools/release.py (which pushes make a release, the version bump from
PR titles, the notes, latest.json), make_manifest.py's file set by repo path,
and the workflow that runs them (D-29)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
import make_manifest  # noqa: E402
import release  # noqa: E402

REPO = "cjoshmartin/billboard-badge-apps"


# ---------------------------------------------------------------- the bump


@pytest.mark.parametrize("title,body,bump", [
    ("fix: the label overlaps the names", "", "patch"),
    ("feat: show the version in the log", "", "minor"),
    ("feat(photos): a second photo source", "", "minor"),
    ("Feat: capitals are fine", "", "minor"),
    ("feat!: a new settings format", "", "major"),
    ("fix!: drop the old cache", "", "major"),
    ("refactor!: anything with a bang", "", "major"),
    ("feat(remote)!: scoped and breaking", "", "major"),
    ("fix: small", "Some text.\n\nBREAKING CHANGE: the cache format changed", "major"),
    ("feat: x", "BREAKING-CHANGE: y", "major"),
    ("fix: x", "- BREAKING CHANGE: in a list", "major"),
    ("fix: x", "This mentions a BREAKING CHANGE mid-sentence only", "patch"),
    ("fix: x", "breaking change: lower case isn't the footer", "patch"),
    ("O1: remote settings and updates from GitHub", "", "patch"),
    ("chore: bump", "", "patch"),
    ("docs: a typo", "", "patch"),
    ("feat:", "", "patch"),  # no description: not a conventional title
    ("feature: not the type", "", "patch"),
    ("Merge pull request #12 from x/y", "", "patch"),
    ("", "", "patch"),
    (None, None, "patch"),
])
def test_bump_of(title, body, bump):
    assert release.bump_of(title, body) == bump


def test_biggest_and_bump_version():
    assert release.biggest(["patch", "minor", "patch"]) == "minor"
    assert release.biggest(["patch", "major", "minor"]) == "major"
    assert release.biggest([]) is None
    assert release.bump_version(None, "patch") == "1.0.0"
    assert release.bump_version(None, "major") == "1.0.0"
    assert release.bump_version("1.2.3", "patch") == "1.2.4"
    assert release.bump_version("1.2.3", "minor") == "1.3.0"
    assert release.bump_version("1.2.3", "major") == "2.0.0"
    assert release.bump_version("1.9.9", "patch") == "1.9.10"
    with pytest.raises(release.ReleaseError):
        release.bump_version("1.2.3-test.1", "patch")


def test_tags():
    tags = ["v1.0.0", "v1.10.0", "v1.9.0", "v1.0.0-test.1", "v1.0.1-test.2", "v1.0.1-test.10", "badge-1",
            "v2", "1.5.0", "v1.11.0+build", "v3.0.0-rc.1", "vtest"]
    assert release.tag_versions(tags) == ["1.0.0", "1.9.0", "1.10.0"]
    assert release.tag_versions(tags, "test") == ["1.0.0-test.1", "1.0.1-test.2", "1.0.1-test.10"]


def test_next_version():
    nv = release.next_version
    assert nv([], "minor") == "1.0.0"  # the first release
    assert nv(["v1.0.0"], "patch") == "1.0.1"
    assert nv(["v1.0.0", "v1.2.0", "v1.1.5"], "minor") == "1.3.0"
    assert nv(["v1.2.0", "v1.0.0-test.1"], "patch") == "1.2.1"  # test tags never count
    assert nv(["v1.2.0", "v9.0.0-rc.1"], "patch") == "1.2.1"
    # test mode: from the last test tag, never a plain vX.Y.Z
    assert nv([], "patch", "test") == "1.0.0-test.1"
    assert nv(["v1.0.0-test.1"], "patch", "test") == "1.0.1-test.1"
    assert nv(["v1.0.0-test.1"], "minor", "test") == "1.1.0-test.1"
    assert nv(["v1.2.0"], "patch", "test") == "1.2.1-test.1"
    assert nv(["v1.0.0-test.1", "v1.0.1-test.1", "v1.0.0-test.2"], "patch", "test") == "1.0.2-test.1"


# ---------------------------------------------------------------- one commit -> its PRs


def pr(number, title, body="", base="main", merged=True):
    return {"number": number, "title": title, "body": body, "base": {"ref": base},
            "merged_at": "2026-12-21T00:00:00Z" if merged else None}


def test_change_for_a_merge_commit():
    pulls = lambda repo, sha: [pr(12, "feat: a thing", "BREAKING CHANGE: yes")]  # noqa: E731
    c = release.change_for("a" * 40, REPO, "main", pulls, lambda sha: ("Merge pull request #12 from x/y", ""))
    assert c == [{"sha": "a" * 40, "pr": 12, "title": "feat: a thing", "body": "BREAKING CHANGE: yes",
                  "bump": "major"}]


def test_change_for_skips_open_and_other_base_prs():
    pulls = lambda repo, sha: [pr(3, "feat: open", merged=False), pr(4, "feat: elsewhere", base="dev")]  # noqa
    c = release.change_for("b" * 40, REPO, "main", pulls, lambda sha: ("fix: pushed straight to main", ""))
    assert [(x["pr"], x["title"], x["bump"]) for x in c] == [(None, "fix: pushed straight to main", "patch")]


def test_change_for_a_merge_without_a_pr_here_uses_the_merge_body():
    """An upstream PR merged into this fork: its number isn't ours, but GitHub
    put its title in the merge commit's body."""
    c = release.change_for("c" * 40, REPO, "main", lambda r, s: [],
                           lambda sha: ("Merge pull request #36 from someone/x", "feat: upstream's thing\n\nmore"))
    assert c[0]["pr"] is None and c[0]["title"] == "feat: upstream's thing" and c[0]["bump"] == "minor"


def test_change_for_several_prs():
    pulls = lambda r, s: [pr(5, "fix: a"), pr(6, "feat: b")]  # noqa: E731
    c = release.change_for("d" * 40, REPO, "main", pulls, lambda sha: ("x", ""))
    assert [(x["pr"], x["bump"]) for x in c] == [(5, "patch"), (6, "minor")]


# ---------------------------------------------------------------- the plan


def _plan(commits, titles, tags=(), touch=None, pre=None):
    """commits: shas; titles: {sha: [prs]}, or a str for a direct push."""
    pulls = lambda repo, sha: titles[sha] if isinstance(titles[sha], list) else []  # noqa: E731
    message = lambda sha: (titles[sha] if isinstance(titles[sha], str) else "x", "")  # noqa: E731
    return release.plan(REPO, "HEAD", tags=list(tags), pulls=pulls, commits=commits, pre=pre,
                        touches=touch or (lambda sha: True), message=message)


def test_plan_takes_the_biggest_bump():
    r = _plan(["1", "2", "3"], {"1": [pr(7, "fix: a")], "2": [pr(8, "feat: b")], "3": "chore: c"}, ["v1.4.2"])
    assert r["release"] and r["version"] == "1.5.0" and r["tag"] == "v1.5.0" and r["bump"] == "minor"
    assert r["latest"] == "1.5.0" and not r["prerelease"]
    assert "- fix: a (#7)" in r["notes"] and "- feat: b (#8)" in r["notes"] and "- chore: c (3)" in r["notes"]
    assert "after v1.4.2" in r["notes"]


def test_plan_ignores_commits_that_dont_change_the_badge():
    touch = lambda sha: sha != "2"  # noqa: E731  (2 is docs only)
    r = _plan(["1", "2"], {"1": [pr(7, "fix: a")], "2": [pr(8, "feat!: docs")]}, ["v1.4.2"], touch)
    assert r["version"] == "1.4.3" and "#8" not in r["notes"]


def test_plan_nothing_for_the_badge_no_release():
    r = _plan(["1", "2"], {"1": [pr(7, "feat: docs")], "2": "fix: bridge"}, ["v1.4.2"], lambda sha: False)
    assert not r["release"] and r["version"] == "" and r["latest"] == "1.4.2"
    r = _plan([], {}, [])
    assert not r["release"] and r["latest"] == ""


def test_plan_first_release_is_1_0_0():
    r = _plan(["1"], {"1": [pr(10, "feat!: everything")]})
    assert r["version"] == "1.0.0" and "the first one" in r["notes"] and "first release is 1.0.0" in r["notes"]


def test_plan_same_pr_once_in_the_notes():
    r = _plan(["1", "2"], {"1": [pr(7, "fix: a")], "2": [pr(7, "fix: a")]}, ["v1.0.0"])
    assert r["notes"].count("#7") == 1


def test_plan_refuses_an_existing_tag(monkeypatch):
    monkeypatch.setattr(release, "next_version", lambda tags, bump, pre=None: "1.0.0")
    with pytest.raises(release.ReleaseError, match="exists"):
        _plan(["1"], {"1": "fix: x"}, ["v1.0.0"])


def test_plan_test_mode_never_makes_a_real_tag():
    r = _plan(["1"], {"1": "fix: x"}, ["v1.2.0"], pre="test")
    assert r["version"] == "1.2.1-test.1" and r["prerelease"]
    r = _plan(["1"], {"1": "feat: x"}, ["v1.2.0", "v1.2.1-test.1"], pre="test")
    assert r["version"] == "1.3.0-test.1"
    r = _plan([], {}, ["v1.2.0", "v1.2.1-test.1"], pre="test")
    assert not r["release"] and r["latest"] == "1.2.1-test.1"


# ---------------------------------------------------------------- real git: which commits count


@pytest.fixture
def repo(tmp_path, monkeypatch):
    d = tmp_path / "repo"
    d.mkdir()

    def g(*a):
        return subprocess.run(["git", "-C", str(d)] + list(a), check=True, capture_output=True,
                              text=True).stdout.strip()

    g("init", "-q", "-b", "main")
    g("config", "user.email", "t@example.com")
    g("config", "user.name", "t")
    monkeypatch.setattr(release, "ROOT", str(d))

    def commit(path, text, msg):
        p = d / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        g("add", "-A")
        g("commit", "-qm", msg)
        return g("rev-parse", "HEAD")

    commit("my_apps/apps.txt", "photos\n", "apps")
    return d, g, commit


def test_touches_badge(repo):
    d, g, commit = repo
    t = release.touches_badge
    assert t(commit("firmware/badge/main.py", "x", "fw"))
    assert t(commit("my_apps/photos/badge/photos.py", "x", "app"))
    assert t(commit("my_apps/photos/data/certs/a.der", "x", "data"))
    assert not t(commit("my_apps/photos/tests/test_x.py", "x", "tests"))
    assert not t(commit("my_apps/hello/badge/hello.py", "x", "an app not in apps.txt"))
    assert t(commit("my_apps/apps.txt", "photos\nhello\n", "add hello"))
    assert t(commit("my_apps/hello/badge/hello.py", "y", "now it is"))
    assert not t(commit("firmware/badge/fwguard.py", "x", "USB only"))
    assert not t(commit("firmware/badge/data/gallery/1.png", "x", "stock art"))
    assert not t(commit("firmware/badge/data/panel_config.json", "{}", "create-only"))
    assert not t(commit("docs/x.md", "x", "docs"))
    assert not t(commit("bridge/x.py", "x", "bridge"))
    assert not t(commit("tools/release.py", "x", "tooling"))
    assert not t(commit("remote/badge.json", "{}", "settings"))
    (d / "firmware/badge/main.py").unlink()
    g("add", "-A")
    g("commit", "-qm", "delete")
    assert t(g("rev-parse", "HEAD"))  # a deletion counts too


def test_commits_in_range(repo):
    d, g, commit = repo
    a = commit("a.txt", "1", "a")
    g("tag", "v1.0.0")
    g("checkout", "-qb", "feature")
    commit("b.txt", "1", "b1")
    commit("b.txt", "2", "b2")
    g("checkout", "-q", "main")
    g("merge", "-q", "--no-ff", "feature", "-m", "Merge pull request #1 from x/feature")
    m = g("rev-parse", "HEAD")
    c = commit("c.txt", "1", "c")
    assert release.commits_in_range("v1.0.0", "HEAD") == [m, c]  # first parent only
    assert release.commits_in_range(None, "HEAD", before=m) == [c]
    assert release.commits_in_range(None, "HEAD", before="0" * 40) == [c]  # a new branch: just HEAD
    assert release.commits_in_range(None, "HEAD", before=None) == [c]
    assert release.commits_in_range(None, "HEAD", before="f" * 40) == [c]  # unknown (force push)
    assert a


# ---------------------------------------------------------------- make_manifest's set, by repo path


def test_badge_path_matches_the_build_set():
    import install

    apps = install.apps()
    built = make_manifest.files_for()
    for badge, local in built.items():
        rel = Path(local).resolve().relative_to(ROOT).as_posix()
        assert make_manifest.badge_path(rel, apps) == badge, rel
    # and everything install.py copies from git but a build leaves out maps to None
    for badge, local in install.plan(secrets=False).items():
        if badge not in built:
            rel = Path(local).resolve().relative_to(ROOT).as_posix()
            assert make_manifest.badge_path(rel, apps) is None, rel


def test_build_by_version(tmp_path):
    man = make_manifest.build("1.2.0", str(tmp_path), commit="a" * 40)
    d = tmp_path / "builds" / "v1.2.0"
    assert man["version"] == "1.2.0" and man["ref"] == "v1.2.0"
    assert make_manifest.check(str(d))["version"] == "1.2.0"
    off = 0
    blob = (d / "bundle.bin").read_bytes()
    for e in man["files"]:
        if e["path"] == "/version.json":
            ver = json.loads(blob[off:off + e["size"]])
        off += e["size"]
    assert ver["version"] == "1.2.0" and ver["ref"] == "v1.2.0" and ver["source"] == "github"
    for bad in ("v1.2.0", "1.2", "1.2.0+3.gabc", "badge-2", ""):
        with pytest.raises(make_manifest.BuildError):
            make_manifest.build(bad, str(tmp_path))


# ---------------------------------------------------------------- latest.json and the CLI


def test_write_latest(tmp_path):
    with pytest.raises(release.ReleaseError, match="no build"):
        release.write_latest(str(tmp_path), "1.2.0")
    make_manifest.build("1.2.0", str(tmp_path), commit="a" * 40)
    assert release.write_latest(str(tmp_path), "1.2.0")
    doc = json.loads((tmp_path / "latest.json").read_text())
    assert doc == {"v": 1, "version": "1.2.0", "tag": "v1.2.0", "commit": "a" * 40}
    assert not release.write_latest(str(tmp_path), "1.2.0")  # unchanged: nothing to commit
    import _remote

    assert _remote.fetch_latest(lambda p, c: (200, (tmp_path / "latest.json").read_bytes())) == "1.2.0"


def test_cli_writes_github_output(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(release, "plan", lambda *a, **k: {
        "release": True, "version": "1.3.0", "tag": "v1.3.0", "prerelease": False, "bump": "minor",
        "latest": "1.3.0", "notes": "notes\n", "changes": [{"sha": "a" * 40, "bump": "minor", "pr": 9,
                                                             "title": "feat: x"}]})
    out, notes = tmp_path / "out", tmp_path / "notes.md"
    assert release.main(["plan", "--repo", REPO, "--head", "x", "--notes", str(notes),
                         "--github-output", str(out)]) == 0
    assert out.read_text().splitlines() == ["release=true", "version=1.3.0", "tag=v1.3.0", "prerelease=false",
                                            "bump=minor", "latest=1.3.0"]
    assert notes.read_text() == "notes\n"
    assert "release: v1.3.0 (minor)" in capsys.readouterr().out


# ---------------------------------------------------------------- the workflow


def test_the_workflow():
    wf = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    assert not (ROOT / ".github" / "workflows" / "badge-build.yml").exists()  # retired with badge-N
    assert "branches: [main]" in wf and "tags:" not in wf
    assert "concurrency:" in wf and "cancel-in-progress: false" in wf
    assert "fetch-depth: 0" in wf and "git fetch --force --tags origin" in wf
    # everything off main is a test release
    assert "PRE: ${{ github.ref_name != 'main' && 'test' || '' }}" in wf
    assert "--prerelease --latest=false" in wf
    # order: build, publish the build, tag and release, then latest.json
    steps = ["name: Plan", "name: Build", "name: Publish the build", "name: Tag and release",
             "name: Point latest.json at it"]
    assert [wf.index(s) for s in steps] == sorted(wf.index(s) for s in steps)
    assert "tools/release.py plan" in wf and "tools/release.py latest" in wf
    assert "make_manifest.py build --version" in wf and "make_manifest.py check" in wf
    yaml = pytest.importorskip("yaml")
    doc = yaml.safe_load(wf)
    assert doc["permissions"] == {"contents": "write"}

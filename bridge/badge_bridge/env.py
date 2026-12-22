"""Load photo-screensaver's `core` and `screen` (unchanged, from the submodule) set up for this Mac.

Everything here happens once, at import, before anything else touches `core`:

* PHOTO_SAVER_CONFIG and PHOTO_SAVER_STATE point at this bridge's own config and pool, so the badge's
  record is separate from the PC screensaver's.
* `api_key()` reads the macOS Keychain instead of Linux's `secret-tool`.
* "badge" is added to `core.LABELS`, so a report tags the photo `Screensaver/Badge`.
* The pool target defaults to 1000 instead of 5000.
* `offline_photos` defaults to 0: the screensaver's offline copies (photo-screensaver 2026-12) aren't used here,
  and no photos are kept on this Mac.
"""
import ast, os, secrets, subprocess, sys, json
from pathlib import Path

HOME = Path.home()
CONFIG = Path(os.environ.setdefault("PHOTO_SAVER_CONFIG", str(HOME / ".config/badge-photo-bridge/config.json")))
STATE = Path(os.environ.setdefault("PHOTO_SAVER_STATE", str(HOME / ".local/state/badge-photo-bridge")))
os.environ.setdefault("PHOTO_SAVER_CACHE", str(HOME / ".cache/badge-photo-bridge"))     # unused: offline_photos is 0
VENDOR = Path(__file__).resolve().parent.parent / "vendor/photo-screensaver/lib"
KEYCHAIN_SERVICE = "immich-screensaver"

if not (VENDOR / "core.py").exists():
    raise ImportError(f"photo-screensaver isn't checked out at {VENDOR}. Run: git submodule update --init")
sys.path.insert(0, str(VENDOR))

import core  # noqa: E402
import screen  # noqa: E402

# Bridge settings, kept in the same config file as photo-screensaver's own
BRIDGE_DEFAULTS = {
    "port": 8765,
    "bind": "0.0.0.0",
    "style": "guide",             # "guide": the upstream README's remap to palette.gif; "bridge": the two-axis dither
    "red": 0.5,                   # style "bridge" only: 0 never uses red ink, 1 uses it readily (like photo_upload's slider)
    "gray_level": 150,            # how light the B1 panel's gray looks, 0-255 (T0 measures it)
    "check_every_minutes": 10,    # a background check runs this long after the last one finished
    "history": 50,                # photos remembered per badge, for "previous"
    "score_every_minutes": 10,    # Q1: a background scoring run starts this long after the last one finished
    "min_score": None,            # Q1 selection, off by default: dir=next only picks photos scoring at least this,
    "keep_top_pct": None,         # or only the best this % (min_score wins if both are set)
    "min_keep": 50,               # with fewer photos passing, selection is ignored so the frame never runs dry
    "content_score": True,        # Q2: ask the vision model what is in each cleared photo, for the score
    "content_every_minutes": 5,   # Q2: minutes between content runs (each up to 60 minutes, yielding to the check)
    "content_model": None,        # Q2: the Ollama model to ask; None: the check's vision_model
}
FIRST_CONFIG = {
    "immich_url": "",
    "vision_url": "http://127.0.0.1:11434",
    "vision_model": "qwen3.5:4b",
    "pool_target": 1000,
    "show_names": True,
    **BRIDGE_DEFAULTS,
}

core.DEFAULTS["pool_target"] = 1000
core.DEFAULTS["offline_photos"] = 0     # the screensaver keeps photos for when Immich is down; the bridge keeps none
core.LABELS.setdefault("badge", "Badge")


def keychain_key():
    """The Immich API key from the login Keychain (the same service name the PC uses)."""
    if os.environ.get("PHOTO_SAVER_TEST_KEY"):
        return os.environ["PHOTO_SAVER_TEST_KEY"]
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"],
                           capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        raise core.ImmichError("the Keychain can't be read")
    if r.returncode or not r.stdout.strip():
        raise core.ImmichError("no Immich API key is stored yet")
    return r.stdout.strip()


# `screen` did `from core import api_key`, so it holds its own reference too
core.api_key = screen.api_key = keychain_key


def ensure_config():
    """Create the config with a fresh token if it's missing, and add a token (for the badge) or a rating key (for
    the rating page, Q1) if it has none. Mode 600."""
    CONFIG.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    c = json.loads(CONFIG.read_text()) if CONFIG.exists() else dict(FIRST_CONFIG)
    if not c.get("token") or not c.get("rating_key"):
        c["token"] = c.get("token") or secrets.token_urlsafe(24)
        c["rating_key"] = c.get("rating_key") or secrets.token_urlsafe(18)
        tmp = CONFIG.with_suffix(".tmp")
        tmp.write_text(json.dumps(c, indent=2) + "\n")
        tmp.chmod(0o600)
        tmp.replace(CONFIG)
    CONFIG.chmod(0o600)
    return config()


def config():
    """photo-screensaver's settings plus the bridge's."""
    return {**BRIDGE_DEFAULTS, **core.config()}


def _who_is_in():
    """saver.py's who_is_in(), taken from its source. saver.py itself imports GTK, which this Mac doesn't have."""
    tree = ast.parse((VENDOR / "saver.py").read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "who_is_in")
    ns = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(VENDOR / "saver.py"), "exec"), ns)
    return ns["who_is_in"]


who_is_in = _who_is_in()

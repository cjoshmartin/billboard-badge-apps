"""Test setup: never touch the real config, pool or Keychain. This runs before badge_bridge (and so core) is imported."""
import os, sys, tempfile
from pathlib import Path

_tmp = Path(tempfile.mkdtemp(prefix="badge-bridge-test-"))
os.environ["PHOTO_SAVER_CONFIG"] = str(_tmp / "config.json")
os.environ["PHOTO_SAVER_STATE"] = str(_tmp / "state")
os.environ["PHOTO_SAVER_CACHE"] = str(_tmp / "cache")
os.environ["PHOTO_SAVER_TEST_KEY"] = "test-key"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "tests"))

#!/bin/bash
# Install or update the photo frame bridge as a launchd LaunchAgent on this Mac.
#
#   bridge/install.sh              install or update, then (re)start it
#   bridge/install.sh --uninstall  stop it and remove the LaunchAgent (keeps the config, pool and logs)
#
# The code is copied to ~/.local/share/badge-photo-bridge, so the service keeps working whatever happens
# to this checkout. Run it again after pulling changes.
set -euo pipefail

LABEL=com.cjoshmartin.badge-photo-bridge
SRC="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$HOME/.local/share/badge-photo-bridge"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/badge-photo-bridge.log"
CONFIG="$HOME/.config/badge-photo-bridge/config.json"
DOMAIN="gui/$(id -u)"
PYTHON="${PYTHON:-/opt/homebrew/bin/python3}"

if [[ "${1:-}" == "--uninstall" ]]; then
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "Stopped and removed $LABEL. Left in place: $APP_DIR, $CONFIG, ~/.local/state/badge-photo-bridge, $LOG"
  exit 0
fi

if [[ ! -f "$SRC/vendor/photo-screensaver/lib/core.py" ]]; then
  echo "photo-screensaver isn't checked out. Run: git submodule update --init bridge/vendor/photo-screensaver" >&2
  exit 1
fi
command -v tesseract >/dev/null || [[ -x /opt/homebrew/bin/tesseract ]] || {
  echo "tesseract is missing: brew install tesseract" >&2; exit 1; }
[[ -x "$PYTHON" ]] || { echo "No Python at $PYTHON (set PYTHON=...)" >&2; exit 1; }

echo "Copying the bridge to $APP_DIR"
mkdir -p "$APP_DIR/vendor/photo-screensaver"
rsync -a --delete --exclude __pycache__ "$SRC/badge_bridge/" "$APP_DIR/badge_bridge/"
rsync -a --delete --exclude __pycache__ "$SRC/vendor/photo-screensaver/lib/" "$APP_DIR/vendor/photo-screensaver/lib/"
cp "$SRC/vendor/photo-screensaver/LICENSE" "$SRC/requirements.txt" "$APP_DIR/" 2>/dev/null || true
git -C "$SRC/vendor/photo-screensaver" rev-parse HEAD > "$APP_DIR/vendor/photo-screensaver/COMMIT" 2>/dev/null || true

if [[ ! -x "$APP_DIR/.venv/bin/python" ]]; then
  "$PYTHON" -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/pip" install -q --disable-pip-version-check -r "$SRC/requirements.txt"

# Creates the config with a fresh token (mode 600) if there isn't one yet
(cd "$APP_DIR" && .venv/bin/python -m badge_bridge token >/dev/null)

mkdir -p "$(dirname "$PLIST")" "$(dirname "$LOG")"
sed -e "s|@APP_DIR@|$APP_DIR|g" -e "s|@LOG@|$LOG|g" \
    -e "s|@PATH@|/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin|g" \
    "$SRC/launchd/$LABEL.plist.template" > "$PLIST"
plutil -lint "$PLIST" >/dev/null

launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
# bootout returns before the old process has gone; bootstrap fails with EIO until it has
for _ in 1 2 3 4 5 6 7 8 9 10; do
  launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null && break
  sleep 1
done
launchctl print "$DOMAIN/$LABEL" >/dev/null

PORT=$("$APP_DIR/.venv/bin/python" -c "import json; print(json.load(open('$CONFIG')).get('port', 8765))")
for _ in $(seq 1 20); do
  curl -fsS "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && break
  sleep 0.5
done
echo "Running as $LABEL on port $PORT. Logs: $LOG"
curl -sS "http://127.0.0.1:$PORT/health" || { echo "It isn't answering yet; see $LOG" >&2; exit 1; }

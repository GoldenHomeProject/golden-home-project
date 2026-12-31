#!/usr/bin/env bash
# Daily (16:20): deletes 8 of the 97 pins Ian approved for deletion on 12/31 (delete_bad_pins.py).
# Same browser hygiene as run_rating_pin_fix.sh; skips if another Pinterest job holds the profile.
set -u
REPO="$HOME/golden-home-project"
PY="$HOME/.ghp-engagement/venv/bin/python"
PROFILE="$HOME/.config/ghp-chromium"
if pgrep -f "post_pinterest.py|pin_stats.py|fix_rating_pins.py" >/dev/null; then
  echo "[delete-pins] another Pinterest job is running - skipping today"; exit 0
fi
for p in $(pgrep -f "config/ghp-chromium"); do
  c=$(cat "/proc/$p/comm" 2>/dev/null)
  case "$c" in chrome*|chromium*) kill "$p" ;; esac
done
sleep 2
rm -f "$PROFILE"/Singleton* 2>/dev/null
cd "$REPO" || exit 1
exec timeout 3000 xvfb-run -a "$PY" -u automation/delete_bad_pins.py "$@"

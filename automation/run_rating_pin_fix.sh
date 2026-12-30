#!/usr/bin/env bash
# Daily (14:10): takes ratings and prices out of 5 live pins (fix_rating_pins.py). Same browser
# hygiene as run_pinterest_post.sh; skips if the poster or pin_stats holds the profile.
set -u
REPO="$HOME/golden-home-project"
PY="$HOME/.ghp-engagement/venv/bin/python"
PROFILE="$HOME/.config/ghp-chromium"
if pgrep -f "post_pinterest.py|pin_stats.py" >/dev/null; then
  echo "[rating-pins] another Pinterest job is running - skipping today"; exit 0
fi
for p in $(pgrep -f "config/ghp-chromium"); do
  c=$(cat "/proc/$p/comm" 2>/dev/null)
  case "$c" in chrome*|chromium*) kill "$p" ;; esac
done
sleep 2
rm -f "$PROFILE"/Singleton* 2>/dev/null
cd "$REPO" || exit 1
exec timeout 3000 xvfb-run -a "$PY" -u automation/fix_rating_pins.py

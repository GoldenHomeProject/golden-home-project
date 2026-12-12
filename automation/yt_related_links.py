#!/usr/bin/env python3
"""yt_related_links.py — which Shorts still need their weekly video set as "Related video".

Links in Shorts descriptions/comments are not tappable (YouTube, Aug 2023). The one tappable
link in the Shorts player is the Related video under the channel name, and the weekly
landscape video (weekly_youtube.py) is the one whose description links DO work. So every
Short should point at the weekly video that features its product.

The setting exists only in YouTube Studio (no API), so the Claude scheduled task
"ghp-yt-related-video" sets it in Ian's Chrome; this script only finds what is owed and
records what was done.

  python3 automation/yt_related_links.py pending          # JSON list, newest week first
  python3 automation/yt_related_links.py mark SHORT WEEKLY
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "automation" / "logs"
STATE = ROOT / "social" / "yt_related_state.json"


def _state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {"done": {}}


def pending() -> list[dict]:
    done = _state()["done"]
    out, seen = [], set()
    for f in sorted(LOGS.glob("weekly_yt_*.json"), reverse=True):   # newest week wins
        try:
            w = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if not w.get("youtube"):
            continue
        hint = date.fromisoformat(w["date"]).strftime("(%b %-d)")
        for s in w.get("shorts") or []:
            if s in done or s in seen:
                continue
            seen.add(s)
            out.append({"short": s, "weekly": w["youtube"], "weekly_title_contains": hint,
                        "studio_url": f"https://studio.youtube.com/video/{s}/edit"})
    return out


def mark(short: str, weekly: str) -> None:
    st = _state()
    st["done"][short] = {"weekly": weekly, "set": date.today().isoformat()}
    STATE.write_text(json.dumps(st, indent=1) + "\n")
    print(f"recorded {short} -> {weekly}")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "pending":
        print(json.dumps(pending(), indent=1))
    elif len(sys.argv) == 4 and sys.argv[1] == "mark":
        mark(sys.argv[2], sys.argv[3])
    else:
        sys.exit(__doc__)

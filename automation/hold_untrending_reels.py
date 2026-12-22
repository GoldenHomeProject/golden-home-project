#!/usr/bin/env python3
"""hold_untrending_reels.py: keep every posting queue to CURRENT content, and let it drain.

Ian, 2026-11-04: "hold the old reels, only post trending ones".
Ian, 2026-12-15: "fix the IG queue backlog so it drains, only current trending content
should be posted that will get clicks and revenue ... and that is true for all channels."

Before 2026-12-15 this held only Instagram REELS, and nothing ever left the queue: 359
"pending" entries, 226 of them scripts from May that the reel producer can never render
(it only looks back 7 days), 70 held reels nobody would post, and their media kept the
Pages artifact over its 900 MB guard. "Current" now comes from automation/trend_gate.py,
the same test every poster applies at post time.

Instagram (social/post_queue.json), every unposted entry of every type:
  * made more than 14 days ago     -> "superseded_<today>_stale" (retired, trending or not:
                                      that bound is what makes the queue drain)
  * current                        -> "ready" (released if it was held)
  * not current                    -> "held_not_trending" (may come back onto the chart)
  * "awaiting_video", script > 7d  -> "superseded_<today>_never_rendered"
Pinterest (social/pinterest_queue.json): an unposted pin made more than 14 days ago is marked
blocked ("stale_..."); post_pinterest.py never posts a blocked pin. Younger pins that are not
current stay queued and are skipped at post time until their product charts again.

Nothing is deleted. Statuses are kept in the queue, files stay in git.
Runs on the Pi at 07:30 and 18:30 ET, after chart_scan.py (05:40) and before the IG poster.
    python3 automation/hold_untrending_reels.py [--dry]
"""
import json
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "automation"))
import trend_gate  # noqa: E402

IGQ = ROOT / "social" / "post_queue.json"
PINQ = ROOT / "social" / "pinterest_queue.json"
RETIRE_AFTER_DAYS = 14
RENDER_LOOKBACK_DAYS = 7      # reel_producer.LOOKBACK_DAYS


def _done(e: dict) -> bool:
    s = str(e.get("status") or "")
    return bool(e.get("posted_at") or e.get("pin_id") or e.get("posted") or s == "posted"
                or s.startswith("superseded") or e.get("blocked"))


def _on_instagram_already() -> set:
    """Reel files the daily poster has put on Instagram. It never touches this queue, so they
    stayed "ready" here and could go out a second time (found 2026-12-22)."""
    out = set()
    for f in (ROOT / "automation" / "logs").glob("gh_post_*.json"):
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if d.get("instagram") and d.get("video"):
            out.add(str(d["video"]).rsplit("/", 1)[-1])
    return out


def sweep_instagram(today, stamp) -> Counter:
    raw = json.loads(IGQ.read_text())
    q = raw if isinstance(raw, list) else raw.get("queue", [])
    n = Counter()
    shipped = _on_instagram_already()
    for e in q:
        if not isinstance(e, dict) or _done(e):
            continue
        if str(e.get("video_url") or "").rsplit("/", 1)[-1] in shipped:
            e["status"] = f"superseded_{stamp}_already_posted"
            n["retired_posted"] += 1
            continue
        made = trend_gate.entry_date(e)
        age = (today - made).days if made else 999
        status = e.get("status") or "ready"
        if status in ("awaiting_video", "awaiting_asin"):
            if age > RENDER_LOOKBACK_DAYS:
                e["status"] = f"superseded_{stamp}_never_rendered"
                n["retired_unrendered"] += 1
            continue
        if status not in ("ready", "held_not_trending"):
            continue
        ok, why = trend_gate.is_current(e, today)
        if age > RETIRE_AFTER_DAYS:
            # Hard age limit, trending or not: at one queue post a day, anything still
            # here after two weeks never will post, and a product still selling gets
            # fresh content from today's generators anyway. This is what drains the queue.
            e["status"] = f"superseded_{stamp}_stale"
            e["retired_reason"] = f"{age}d old; {why}"
            n["retired_stale"] += 1
        elif ok:
            if status != "ready":
                e["status"] = "ready"
                n["released"] += 1
            n["ready"] += 1
        else:
            if status != "held_not_trending":
                n["held"] += 1
            e["status"] = "held_not_trending"
            n["on_hold"] += 1
    return raw, n


def sweep_pinterest(today, stamp):
    q = json.loads(PINQ.read_text())
    n = Counter()
    for p in q:
        if not isinstance(p, dict) or _done(p):
            continue
        ok, why = trend_gate.is_current(p, today)
        made = trend_gate.entry_date(p)
        age = (today - made).days if made else 999
        if age > RETIRE_AFTER_DAYS:
            p["blocked"] = True
            p["blocked_reason"] = f"stale_{stamp}: {age}d old; {why}"
            n["retired_stale"] += 1
        elif ok:
            n["current"] += 1
        else:
            n["waiting"] += 1
    return q, n


def main() -> int:
    dry = "--dry" in sys.argv
    today = datetime.now(timezone.utc).date()
    stamp = today.isoformat()
    print(f"[trend-sweep] {trend_gate.chart_status()}")
    ig, n_ig = sweep_instagram(today, stamp)
    pins, n_pin = sweep_pinterest(today, stamp)
    print(f"[trend-sweep] instagram: {dict(n_ig)}")
    print(f"[trend-sweep] pinterest: {dict(n_pin)}")
    if dry:
        print("[trend-sweep] dry run - nothing written")
        return 0
    changed = []
    for path, data, n in ((IGQ, ig, n_ig), (PINQ, pins, n_pin)):
        if any(n[k] for k in ("released", "held", "retired_stale", "retired_unrendered", "retired_posted")):
            path.write_text(json.dumps(data, indent=2))
            changed.append(str(path))
    if changed:
        def _git(*a):
            return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True)
        _git("add", *changed)
        _git("-c", "user.name=GHP Ops", "-c", "user.email=goldenhomeprojectllc@gmail.com",
             "commit", "-q", "-m",
             f"queues: trend sweep {stamp} (ig {dict(n_ig)}; pins {dict(n_pin)})")
        _git("-c", "rebase.autoStash=true", "pull", "--rebase", "-q", "origin", "main")
        r = _git("push", "-q", "origin", "main")
        print("[trend-sweep] pushed" if r.returncode == 0 else f"[trend-sweep] push failed {r.stderr[:150]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

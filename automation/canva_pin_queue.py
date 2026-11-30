#!/usr/bin/env python3
"""canva_pin_queue.py — queue product pins whose IMAGE was made in Canva.

Ian, 2026-11-30: "use canva to make the pin images". Canva is reachable only through the
Canva connector in the Claude desktop app on the Mac, not from this Pi, so the work is
split:
  Mac (daily scheduled task "ghp-canva-pins"): asks this script which products to pin,
      makes each pin in Canva (AI product photo + Pinterest Pin layout), exports a
      1000x1500 PNG and copies it here;
  Pi (this script): writes the queue entry (board, search-led title and description,
      affiliate link) exactly as pinterest_pipeline does, then commits + pushes so the
      06:30 `git reset --hard` cannot erase it.

  python3 automation/canva_pin_queue.py --next 3
  python3 automation/canva_pin_queue.py --add --asin B0XXXXXXXX --image social/pinterest/canva-...png --hook "..."
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "automation"))
import pinterest_pipeline as pp  # noqa: E402
from affiliate_links import build_affiliate_url  # noqa: E402
from brand import price_band, scrub_prices  # noqa: E402
from category_identity import off_niche_hit  # noqa: E402


def _queue() -> list:
    q = pp.load_json(pp.QUEUE_PATH, [])
    return q.get("queue", []) if isinstance(q, dict) else q


def _entry(it: dict) -> dict:
    return {"asin": it["asin"], "product_name": it.get("name") or "",
            "categories": ["home", it.get("category") or ""], "status": "live",
            "verified_price": it.get("price"), "verified_stars": str(it.get("rating") or ""),
            "verified_reviews": it.get("reviews")}


def next_products(n: int) -> list[dict]:
    """Best-ranked chart products not pinned in the last 60 days, whole-store charts first."""
    queue = _queue()
    out = []
    for it in pp.chart_now():
        if len(out) >= n:
            break
        name = it.get("name") or ""
        if pp.already_queued(it["asin"], queue) or off_niche_hit(name) or pp._blocked_product(name):
            continue
        e = _entry(it)
        board, _q = pp.board_for(e)
        out.append({"asin": it["asin"], "name": name, "band": price_band(str(it.get("price") or "")),
                    "chart": it.get("category"), "rank": it.get("rank"),
                    "rating": it.get("rating"), "reviews": it.get("reviews"), "board": board,
                    "search_phrase": pp._search_phrase(board, name)})
    return out


def add(asin: str, image: str, hook: str) -> int:
    it = next((i for i in pp.chart_now(max_age_days=7) if i["asin"] == asin), None)
    if not it:
        print(f"[canva-pin] {asin} is not on a current chart — refusing (chart status is the reason to pin it)")
        return 1
    img = ROOT / image
    if not img.exists():
        print(f"[canva-pin] image missing: {img}")
        return 1
    queue = _queue()
    if pp.already_queued(asin, queue):
        print(f"[canva-pin] {asin} already queued")
        return 0
    e = _entry(it)
    board, _q = pp.board_for(e)
    copy = pp.claude_copy(e, board) or pp.template_copy(e, board)
    now = datetime.now(timezone.utc)
    rel = str(img.relative_to(ROOT))
    entry = {
        "id": f"pin-{now:%Y-%m-%d}-{asin}-canva",
        "asin": asin,
        "board": board,
        "title": scrub_prices(copy["title"])[:100],
        "description": scrub_prices(copy["description"])[:480],
        # Direct to the product: a chart best-seller is a ready-to-buy click.
        "link": build_affiliate_url(asin, "pinterest", subtag="canva"),
        "image_path": rel,
        "media": "image",
        "fallback_image_path": None,
        "image_url": f"{pp.RAW_GH_BASE}/{rel}",
        "queued_at": now.isoformat().replace("+00:00", "Z"),
        "posted": False,
        "source": "canva",
        "overlay_hook": hook,
        "variant": "canva",
        "ai_image": True,   # internal tracking only (no public AI label, Ian 2026-10-19)
    }
    # merge-write: re-read right before writing so a concurrent job is never clobbered
    on_disk = _queue()
    on_disk.append(entry)
    pp.QUEUE_PATH.write_text(json.dumps(on_disk, indent=2))

    def _git(*a):
        return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True, timeout=120)
    _git("add", str(pp.QUEUE_PATH), rel)
    _git("-c", "user.name=GHP Ops", "-c", "user.email=goldenhomeprojectllc@gmail.com",
         "commit", "-q", "-m", f"canva pin: {asin}")
    _git("-c", "rebase.autoStash=true", "pull", "--rebase", "-q", "origin", "main")
    r = _git("push", "-q", "origin", "main")
    print(f"[canva-pin] queued {entry['id']} board={board!r} title={entry['title']!r} "
          f"{'pushed' if r.returncode == 0 else 'PUSH FAILED ' + r.stderr[:150]}")
    return 0 if r.returncode == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--next", type=int)
    ap.add_argument("--add", action="store_true")
    ap.add_argument("--asin")
    ap.add_argument("--image")
    ap.add_argument("--hook", default="")
    a = ap.parse_args()
    if a.next:
        print(json.dumps(next_products(a.next), indent=1))
        return 0
    if a.add and a.asin and a.image:
        return add(a.asin, a.image, a.hook)
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""fb_gift_push.py — last-minute gift-guide photo posts on the Facebook Page (Dec 19-24).

Ian 2026-12-19: "push the holiday gift content on facebook". Facebook is the one channel
whose visitors actually engage, and the days before Christmas are the best buying window
of the 90-day Associates clock. Each run posts ONE gift guide (least recently posted here)
as a photo: a typographic card of today's picks plus a caption with a tappable Amazon link
per pick (Facebook links are tappable; Facebook shares Instagram's tracking ID) and the full
guide page (?src=fb retags its links to the same ID).

Rules kept: only guides rebuilt from today's best-seller scan (gift_guides.py, 05:50) post;
price bands, never exact prices; no delivery promise; affiliate disclosure on every post.
Outside Dec 19-24 it does nothing.

    python3 automation/fb_gift_push.py [--slot am|pm] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "automation"))
import brand_ab  # noqa: E402
import cc_links  # noqa: E402
from brand import price_band  # noqa: E402

GUIDES = ROOT / "social" / "gift_guides.json"
STATE = ROOT / "social" / "fb_gift_push.json"
TOKENS = ROOT / "automation" / "logs" / "meta_tokens.json"
OUT_DIR = Path.home() / ".ghp-engagement" / "fb_gift"
PAGE_ID = "973754055831729"
GRAPH = "https://graph.facebook.com/v21.0"
SITE = "https://goldenhomeproject.com"
FIRST, LAST = date(2026, 12, 19), date(2026, 12, 24)


def link(asin: str, today: date) -> str:
    """Running Creator Connections campaign -> its deeplink; else /dp/ on Facebook's ID."""
    return (cc_links.campaign_link(asin, today.isoformat())
            or f"https://www.amazon.com/dp/{asin}?tag=ghpig-20&ascsubtag=ghp-fb-gift-{today:%Y%m%d}")


def pick_guide(guides: dict, state: list, today: date) -> str | None:
    fresh = [s for s, g in guides.items()
             if g.get("updated") == today.isoformat() and len(g.get("picks", [])) >= 3]
    if not fresh:
        return None
    last = {}
    for e in state:
        last[e["guide"]] = max(last.get(e["guide"], ""), e["date"] + e["slot"])
    return min(fresh, key=lambda s: (last.get(s, ""), s))


def caption(g: dict, slug: str, today: date) -> str:
    picks = g["picks"][:6]
    title = g["title"]
    head = title if "last" in title.lower() else f"Last-Minute {title}"
    low_r = min(p.get("rating") or 0 for p in picks)
    low_n = min(p.get("reviews") or 0 for p in picks)
    lines = [f"🎁 {head}", "",
             f"{len(picks)} picks from what's selling on Amazon right now, each rated "
             f"{low_r:g}★ or higher across {low_n:,}+ ratings:", ""]
    for i, p in enumerate(picks, 1):
        band = price_band(str(p.get("price") or "")).lower()
        lines.append(f"{i}. {p['type']} ({band}): {link(p['asin'], today)}")
    lines += ["", f"Why we picked each one: {SITE}/blog/posts/{slug}.html?src=fb", "",
              "Check the delivery date on the listing before you order.",
              "As an Amazon Associate I earn from qualifying purchases."]
    return "\n".join(lines)


def card(g: dict, out: Path) -> Path:
    picks = g["picks"][:6]
    tiles = [{"type": p["type"], "why": brand_ab.tape_text(p["name"]) or f"{p['rating']} stars on Amazon",
              "band": price_band(str(p.get("price") or ""))} for p in picks]
    head = g["title"] if "last" in g["title"].lower() else f"Last-Minute {g['title']}"
    saved = (brand_ab.W, brand_ab.H)
    brand_ab.W, brand_ab.H = 1080, 1350          # Facebook/IG feed 4:5
    try:
        return brand_ab.b_collage(head, tiles, out, kicker="gift guide")
    finally:
        brand_ab.W, brand_ab.H = saved


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--slot", choices=["am", "pm"], default="am" if datetime.now().hour < 15 else "pm")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    today = date.today()
    if not FIRST <= today <= LAST:
        print(f"[fbgift] {today}: outside the {FIRST}..{LAST} push, nothing to do")
        return 0
    state = json.loads(STATE.read_text()) if STATE.exists() else []
    if any(e["date"] == today.isoformat() and e["slot"] == a.slot for e in state) and not a.dry_run:
        print(f"[fbgift] {today} {a.slot}: already posted")
        return 0
    guides = json.loads(GUIDES.read_text())
    slug = pick_guide(guides, state, today)
    if not slug:
        print(f"[fbgift] {today}: no guide rebuilt today (gift_guides.py) - not posting stale picks")
        return 1
    g = guides[slug]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    img = card(g, OUT_DIR / f"fbgift-{today}-{a.slot}-{slug}.jpg")
    text = caption(g, slug, today)
    print(f"[fbgift] {today} {a.slot}: {slug}\n  image {img}\n" + text)
    if a.dry_run:
        return 0
    tok = json.loads(TOKENS.read_text())["page_access_token"]
    with open(img, "rb") as f:
        r = requests.post(f"{GRAPH}/{PAGE_ID}/photos", data={"message": text, "access_token": tok},
                          files={"source": f}, timeout=120).json()
    pid = r.get("post_id") or r.get("id")
    if not pid:
        print(f"[fbgift] FAILED: {str(r.get('error', r))[:300]}")
        return 1
    state.append({"date": today.isoformat(), "slot": a.slot, "guide": slug, "post_id": pid,
                  "asins": [p["asin"] for p in g["picks"][:6]]})
    STATE.write_text(json.dumps(state, indent=1))
    print(f"[fbgift] posted https://facebook.com/{pid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

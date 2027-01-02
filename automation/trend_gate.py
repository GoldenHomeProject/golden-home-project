"""trend_gate.py: the ONE definition of "current" that every channel posts against.

Ian, 2026-12-15: "only current trending content should be posted that will get clicks and
revenue ... and that is true for all channels." Before this, each poster had its own idea:
Instagram held only reels, Pinterest merely sorted trending pins first and still posted the
rest, and the YouTube/Facebook evening and v2 reels were never checked at post time. Two
gates that read different fields drift apart, so every poster imports this instead.

A post is CURRENT when it was made within the last 14 days, and:
  * it promotes a product that is selling now: on the all-category best-seller scan
    (social/chart_now.json, fresh within 3 days), on that scan in the last 3 days
    (social/chart_seen.json), on a trending roundup from the last 3
    days (social/trending_picks_<date>.json), or in a Creator Connections campaign that has
    not ended (social/creator_connections.json, which pays extra commission), or
  * it is a multi-product format (gift guide, checklist, deals, collage...) built in the
    last few days from that same data. Those carry only a lead ASIN, so their age is the
    honest test; deals expire fastest because a price drop ends.

If the chart scan is missing or stale we cannot tell what is selling, so the gate falls
back to age alone (content made in the last 3 days) and says so in the log. It never
blocks every post because one scraper failed, and it never waves through old content.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOCIAL = ROOT / "social"
CHART_MAX_AGE_DAYS = 3
MAX_AGE_DAYS = 14                   # nothing older posts anywhere, trending or not
FRESH_DAYS = 3                     # fallback window when the chart is unknown
FORMAT_MAX_AGE = {"deals": 2}       # a price drop can end; other formats below
FORMAT_DEFAULT_MAX_AGE = 7
MULTI_FORMATS = {"gift_guide", "checklist", "deals", "collage", "room_cart", "versus",
                 "mistakes", "howto", "size_guide", "editorial"}

_DATE = re.compile(r"(?<!\d)(20\d{2})-?(\d{2})-?(\d{2})(?!\d)")
_ASIN = re.compile(r"(?<![A-Z0-9])(B0[A-Z0-9]{8})(?![A-Z0-9])")
_cache: dict = {}


def _load(p: Path, default):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


def current_asins(today: date | None = None) -> set | None:
    """ASINs selling now, or None when the chart scan is missing/stale (unknown)."""
    today = today or datetime.now(timezone.utc).date()
    if today in _cache:
        return _cache[today]
    cn = _load(SOCIAL / "chart_now.json", {})
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(cn["captured_at"])
        chart = {i["asin"] for i in cn.get("items", []) if i.get("asin")}
        ok = age.days <= CHART_MAX_AGE_DAYS and len(chart) >= 20
    except (KeyError, ValueError, TypeError):
        ok, chart = False, set()
    if not ok:
        _cache[today] = None
        return None
    out = set(chart)
    cut = (today - timedelta(days=CHART_MAX_AGE_DAYS)).isoformat()
    for f in sorted(SOCIAL.glob("trending_picks_*.json"))[-CHART_MAX_AGE_DAYS:]:
        m = _DATE.search(f.name)
        if not m or f"{m[1]}-{m[2]}-{m[3]}" < cut:
            continue
        d = _load(f, [])
        for p in (d if isinstance(d, list) else d.get("picks", [])):
            if isinstance(p, dict) and p.get("asin"):
                out.add(p["asin"])
    # Charts shuffle daily and videos are picked a day or two ahead: on 12/29 both videos had left
    # that morning's chart and neither posted. On a chart in the last 3 days still counts.
    out |= {a for a, seen in _load(SOCIAL / "chart_seen.json", {}).items() if str(seen) >= cut}
    for c in _load(SOCIAL / "creator_connections.json", {}).get("campaigns", []):
        if c.get("asin") and str(c.get("ends", "")) >= today.isoformat():
            out.add(c["asin"])
    _cache[today] = out
    return out


def entry_asins(e: dict) -> set:
    """Every product ASIN a queue/schedule entry promotes."""
    out = set()
    for k in ("asin",):
        if isinstance(e.get(k), str) and e[k]:
            out.add(e[k])
    for k in ("asins", "deal_asins"):
        out |= {a for a in (e.get(k) or []) if isinstance(a, str)}
    for p in e.get("products") or []:
        if isinstance(p, dict) and p.get("asin"):
            out.add(p["asin"])
    if not out and e.get("script_path"):
        s = _load(ROOT / e["script_path"], {})
        a = (s.get("affiliate_strategy") or {}).get("amazon_asin")
        if a:
            out.add(a)
    return out


def entry_date(e: dict) -> date | None:
    """When the content was made: queued_at / date, else a date in its name or file."""
    for k in ("queued_at", "date", "created_at"):
        v = str(e.get(k) or "")
        m = _DATE.search(v)
        if m:
            break
    else:
        m = None
        for k in ("name", "id", "script_path", "video_file", "image_url", "image", "image_path"):
            m = _DATE.search(str(e.get(k) or ""))
            if m:
                break
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def has_text_card(e: dict) -> bool:
    """The entry's video is a reel with text-only cream cards in it (Ian, 2026-12-22: "why am I
    still seeing Instagram posts in this drab style?"). reel_producer holds such reels now;
    this list covers the ones rendered before that."""
    blocked = set(_load(SOCIAL / "reels_text_cards.json", {}).get("files", []))
    return any(str(e.get(k) or "").rsplit("/", 1)[-1] in blocked
               for k in ("video_url", "image_url", "video_file"))


def is_current(e: dict, today: date | None = None) -> tuple[bool, str]:
    """(ok, reason). reason is for the log line."""
    today = today or datetime.now(timezone.utc).date()
    # NY Gen. Bus. Law 396-b(3): a realistic AI person in an ad must be disclosed. Whoever burns
    # "AI-generated model" into the picture sets ai_label; without it nothing posts on any channel.
    if e.get("ai_person") and e.get("ai_label") is not True:
        return False, "AI person without the on-screen AI-generated model label"
    # Stock-photo slides under a generic tip. Entries carried no status, so the 12/22 clean-up
    # missed them and one posted that night (2026-12-23).
    if e.get("source") == "carousel_generator" or "/social/carousels/" in str(e.get("image_urls") or ""):
        return False, "retired stock-photo carousel"
    if has_text_card(e):
        return False, "reel has a text-only card scene"
    made = entry_date(e)
    age = (today - made).days if made else None
    if age is not None and age > MAX_AGE_DAYS:
        return False, f"made {age}d ago (limit {MAX_AGE_DAYS})"
    fmt = str(e.get("format") or "")
    if fmt in MULTI_FORMATS:
        limit = FORMAT_MAX_AGE.get(fmt, FORMAT_DEFAULT_MAX_AGE)
        if age is not None and age <= limit:
            return True, f"{fmt} made {age}d ago"
        return False, f"{fmt} is {age if age is not None else '?'}d old (limit {limit})"
    cur = current_asins(today)
    asins = entry_asins(e)
    if cur is None:   # chart unknown: only brand-new content
        if age is not None and age <= FRESH_DAYS:
            return True, f"chart stale; made {age}d ago"
        return False, "chart stale and content not fresh"
    if not asins:
        if age is not None and age <= FRESH_DAYS:
            return True, f"no product; made {age}d ago"
        return False, "no product ASIN and not fresh"
    hit = asins & cur
    if hit:
        return True, f"{sorted(hit)[0]} selling now"
    return False, f"{','.join(sorted(asins))} not on the charts in the last {CHART_MAX_AGE_DAYS} days"


def chart_status() -> str:
    cur = current_asins()
    return "chart stale/missing (age-only fallback)" if cur is None else f"{len(cur)} current ASINs"

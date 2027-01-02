#!/usr/bin/env python3
"""
Golden Home Project — GitHub Actions Daily Poster
===================================================
Runs in GitHub Actions (cloud) at noon ET daily.
Reads pre-generated videos from the repo, posts to YouTube + IG.

No Claude API needed. Uses YouTube Data API v3 + Meta Graph API.

Usage:
  python3 github_daily_poster.py \\
    --yt-token /tmp/yt_token.json \\
    --meta-token /tmp/meta_tokens.json \\
    --associate-tag goldenhomep0a-20
"""

import argparse
import json
import os
import sys
import time
import requests
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from content_quality_gate import fabrication_match
import trend_gate   # one "current" test for every channel (Ian, 2026-12-15)
import cc_links     # Creator Connections deeplinks (Ian, 2026-12-18)

# ── Paths (relative to repo root in GitHub Actions checkout)
REPO_ROOT   = Path(__file__).parent.parent
VIDEOS_DIR  = REPO_ROOT / "videos" / "transformation"
REELS_DIR   = REPO_ROOT / "social" / "reels"
SCRIPTS_DIR = REPO_ROOT / "automation" / "scripts"
LOGS_DIR    = Path(__file__).parent / "logs"
LOGS_DIR.mkdir(exist_ok=True)


V2_SCHEDULE = REPO_ROOT / "social" / "reel_v2_schedule.json"


def pick_v2_entry(date_str, slot="noon"):
    """Ian-approved v2 trend reels (2026-11-07), one per scheduled date. They take the
    daily slot on alternate days so v1 and v2 run at the same hour for the comparison.

    slot: entries marked "slot": "evening" (the Canva reels, 2026-12-02: the first one
    drew 476 YouTube views in 5 h vs 36-90 for most reels) post ONLY from the 7 PM run,
    so they add a second daily video instead of displacing the noon reel."""
    try:
        sched = json.loads(V2_SCHEDULE.read_text())
    except (OSError, ValueError):
        return None
    posted = already_posted_sources()
    # earliest approved reel that is due and not yet out (a missed day catches up)
    for day in sorted(d for d in sched if d[:10] <= date_str):  # "YYYY-MM-DD evening" keys too
        e = sched[day]
        if (e.get("slot", "noon") == "evening") != (slot == "evening"):
            continue
        if e.get("source") in posted:
            continue
        if not (REELS_DIR / e["video_file"]).exists():
            print(f"  [v2] {e['video_file']} missing - skipping")
            continue
        if e.get("deal_asins") and not deals_still_live(e["deal_asins"]):
            print(f"  [v2] {e['video_file']}: a deal price is no longer down - skipping")
            continue
        # Scheduled days ahead; the product must still be selling on the day it posts.
        ok, why = trend_gate.is_current(e)
        if not ok:
            print(f"  [v2] {e['video_file']}: not current ({why}) - skipping")
            continue
        return dict(e, date=date_str)
    return None


def deals_still_live(asins):
    """A Black Friday deals reel shows our tracked % on screen. Post it only if this
    morning's price_drops.json (Pi, 07:20 ET, committed 07:25) still has every product
    below its 14-day price; otherwise the reel would show a deal that has ended."""
    try:
        p = Path(__file__).resolve().parent.parent / "social" / "price_drops.json"
        drops = {d["asin"]: d for d in json.loads(p.read_text()).get("drops", [])}
    except (OSError, ValueError, KeyError):
        return False
    today = today_str()
    yday = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    return all(a in drops and drops[a].get("observed_to", "") >= yday for a in asins)


def _recently_posted(date_str, days=14):
    """Titles and ASINs this poster shipped in the last `days` days. 11/14 and 11/15 both
    posted "A cup of flour isn't a measurement..." from two different script files."""
    cut = (datetime.strptime(date_str, "%Y-%m-%d") - timedelta(days=days)).strftime("%Y-%m-%d")
    titles, asins = set(), set()
    for log in LOGS_DIR.glob("gh_post_*.json"):
        try:
            d = json.loads(log.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        if str(d.get("date", "")) < cut or not d.get("title"):
            continue
        titles.add(d["title"].strip().lower().rstrip("."))
        try:
            src = json.loads((REPO_ROOT / d.get("source", "")).read_text())
            a = (src.get("affiliate_strategy") or {}).get("amazon_asin")
            if a:
                asins.add(a)
        except (OSError, ValueError, TypeError):
            pass
    return titles, asins


def already_posted_sources():
    """Script paths this poster has already shipped, read off its own logs.

    Widening the search window past a single day means yesterday's reel becomes
    eligible again tomorrow. Without this the poster would republish the same video
    every night until new content appeared - which is exactly what the Instagram
    poster did for six nights in a row once before.
    """
    seen = set()
    for log in LOGS_DIR.glob("gh_post_*.json"):
        try:
            d = json.loads(log.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        # Logs written before 2026-08-28 recorded only the video filename in "video"
        # ("source" held the label "reel_producer"), so match on both or the widened
        # window would happily republish everything already shipped.
        for key in ("source", "video"):
            if d.get(key):
                seen.add(str(d[key]))
    return seen


def _chart_asins():
    try:
        d = json.loads((REPO_ROOT / "social" / "chart_now.json").read_text())
        if (datetime.now(timezone.utc) - datetime.fromisoformat(d["captured_at"])).days > 3:
            return set()
        return {i["asin"] for i in d.get("items", [])}
    except Exception:  # noqa: BLE001  - no scan means no filter, never no post
        return set()


_ON_CHART = _chart_asins()


def pick_dynamic_entry(date_str, lookback_days=7):
    """Build a daily-poster entry from today's reel-producer output.

    Looks for `automation/scripts/reel-<date>-NNN.json` produced by the
    content-engine; if a matching MP4 exists in `social/reels/`, returns
    an entry shape compatible with APRIL_CALENDAR. Returns None if no
    fresh content for `date_str` is available.

    This fixes the 2026-05-12 bug where the cloud cron returned
    "no_content_scheduled" because APRIL_CALENDAR was hard-coded through
    2026-05-10. With this function, parallel-channel attribution
    (prediction #8) becomes testable on the YT side because every reel
    the flywheel renders is now eligible to post.
    """
    if not SCRIPTS_DIR.exists():
        return None
    # Search back from `date_str` rather than demanding a same-day file. The content
    # engine renders at ~17:00 UTC and this poster runs at ~01:15 UTC, so "today" here
    # is the calendar day AFTER the day the scripts were stamped with - the exact-date
    # glob could essentially never match, and the run exited green having posted
    # nothing. That silent miss cost 4 of the last 6 days.
    posted = already_posted_sources()
    recent_titles, recent_asins = _recently_posted(date_str)
    base = datetime.strptime(date_str, "%Y-%m-%d")
    candidates = []
    for back in range(lookback_days + 1):
        day = (base - timedelta(days=back)).strftime("%Y-%m-%d")
        candidates += sorted(SCRIPTS_DIR.glob(f"reel-{day}-*.json"), reverse=True)
    for script_path in candidates:
        if str(script_path.relative_to(REPO_ROOT)) in posted:
            continue
        try:
            data = json.loads(script_path.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        seq = data.get("seq") or script_path.stem.split("-")[-1]
        if isinstance(seq, int):
            seq = f"{seq:03d}"
        script_day = script_path.stem.split("-", 1)[1].rsplit("-", 1)[0]
        video_path = REELS_DIR / f"reel-{script_day}-{seq}.mp4"
        if not video_path.exists():
            continue
        if video_path.name in posted:
            continue
        aff = data.get("affiliate_strategy") or {}
        asin = aff.get("amazon_asin")
        if not asin:
            # Without an ASIN we cannot attribute revenue, so skip rather than
            # post an unattributed reel that would degrade prediction #8.
            print(f"  [dynamic] {script_path.name} has no amazon_asin — skipping")
            continue
        # Only products selling NOW (Ian, 2026-11-04: "only post trending ones").
        ok, why = trend_gate.is_current({"asin": asin, "date": script_day,
                                         "video_file": video_path.name})
        if not ok:
            print(f"  [dynamic] {script_path.name} not current ({why}) - skipping")
            continue
        title = (data.get("hook") or data.get("title") or "").strip().rstrip(".")
        if not title:
            continue
        if title.lower()[:95] in recent_titles or asin in recent_asins:
            print(f"  [dynamic] {script_path.name} repeats a reel/product from the last 14 days - skipping")
            continue
        # Last gate before anything reaches YouTube or Instagram. Reels rendered from
        # scripts written before the 2026-08-26 honesty rules are still in the queue -
        # one has "SO I GAVE UP" burned into the video - and the widened lookback makes
        # them selectable. Nothing claiming experience nobody here had gets published.
        blob = " ".join([
            title, str(data.get("caption", "")),
            " ".join(str(sc.get("on_screen_text", "")) for sc in data.get("scenes", []) or []),
        ])
        bad = fabrication_match(blob)
        if bad:
            print(f"  [dynamic] {script_path.name} claims first-hand use ({bad!r}) — skipping")
            continue
        return {
            "date": date_str,
            "title": title[:95],
            "video_file": video_path.name,
            "video_dir": "reels",  # signals main() to look in REELS_DIR, not VIDEOS_DIR
            "products": [{
                "asin": asin,
                "name": aff.get("primary_product") or "Amazon Find",
                "price": aff.get("price", ""),
            }],
            "ig": True,  # ship to IG every day, not just Saturday, when content is fresh
            "caption_override": data.get("caption", "").strip() or None,
            "source": str(script_path.relative_to(REPO_ROOT)),
        }
    return None

# Content calendar (April 2026)
APRIL_CALENDAR = [
    {"date": "2026-04-01", "title": "I Transformed My Cluttered Kitchen Counter For $47",
     "products": [{"asin": "B08BHBPQHZ", "name": "Airtight Canister Set (4-piece)", "price": "$18.99"},
                  {"asin": "B07WGWFCTS", "name": "Bamboo Utensil Holder", "price": "$12.99"},
                  {"asin": "B08CHWX4S1", "name": "Paper Towel Holder Stand", "price": "$8.99"},
                  {"asin": "B09NQTD6G8", "name": "Bamboo Cutting Board Organizer", "price": "$16.99"}]},
    {"date": "2026-04-02", "title": "I Used the Wrong Pantry Organizers for 3 Years",
     "products": [{"asin": "B07NQVHKX7", "name": "Pantry Organization Bins (10-pack)", "price": "$32.99"},
                  {"asin": "B08BNHBK9N", "name": "Stackable Can Organizer", "price": "$14.99"},
                  {"asin": "B07J5N6HWJ", "name": "Chalk Label Set (reusable)", "price": "$9.99"},
                  {"asin": "B09K3MQVXL", "name": "Turntable Lazy Susan (2-pack)", "price": "$16.99"}]},
    {"date": "2026-04-04", "title": "My Kitchen Looks Like a Magazine Now — $34 Total", "ig": True,
     "products": [{"asin": "B08S8FMWWP", "name": "Minimalist Soap Dispenser Set (3-piece)", "price": "$19.99"},
                  {"asin": "B07ZBQSV97", "name": "Ceramic Sponge Holder", "price": "$8.99"},
                  {"asin": "B09JQRJ8C4", "name": "Small Countertop Tray Organizer", "price": "$12.99"}]},
    {"date": "2026-04-05", "title": "Room by Room Ep 1: The Cabinet Nobody Looks In",
     "products": [{"asin": "B08B3NWK45", "name": "Bamboo Drawer Organizer (expandable)", "price": "$21.99"},
                  {"asin": "B07D8CTHXF", "name": "Small Bins 2-pack", "price": "$11.99"},
                  {"asin": "B01N3LTFQO", "name": "DYMO Label Maker", "price": "$24.99"}]},
    {"date": "2026-04-07", "title": "I Finally Made My Bedroom Feel Like a Hotel",
     "products": [{"asin": "B07XVFBXWF", "name": "Linen Duvet Cover Set (Queen)", "price": "$54.99"},
                  {"asin": "B08JFV6MXQ", "name": "Throw Pillow Covers 4-pack", "price": "$19.99"},
                  {"asin": "B08KGWF5ZM", "name": "Bedside Tray Organizer", "price": "$16.99"}]},
    {"date": "2026-04-09", "title": "I Tested $25 vs $120 Air Purifiers. Here's the Truth.",
     "products": [{"asin": "B07VXKXR8H", "name": "LEVOIT Air Purifier (small room)", "price": "$24.99"},
                  {"asin": "B083PGLT37", "name": "LEVOIT Core 300 Air Purifier", "price": "$99.99"}]},
    {"date": "2026-04-11", "title": "My Nightstand Was a Disaster. $28 Fixed It.", "ig": True,
     "products": [{"asin": "B09G9FKWG3", "name": "Bedside Charging Station (3-port)", "price": "$19.99"},
                  {"asin": "B07WH4KBQB", "name": "Bamboo Bedside Tray", "price": "$14.99"}]},
    {"date": "2026-04-12", "title": "Room by Room Ep 2: The Junk Drawer Doesn't Have to Exist",
     "products": [{"asin": "B08B3NWK45", "name": "Interlocking Drawer Organizer Set", "price": "$18.99"},
                  {"asin": "B07Y9BKMYF", "name": "Cable Management Box", "price": "$19.99"}]},
    {"date": "2026-04-14", "title": "My Bathroom Went From Rental to Spa for $52",
     "products": [{"asin": "B08CZHVQJ4", "name": "Bamboo Over-Toilet Storage Shelf", "price": "$32.99"},
                  {"asin": "B08S8FMWWP", "name": "Bathroom Accessories Set (4-piece)", "price": "$21.99"}]},
    {"date": "2026-04-16", "title": "The Shower Caddy I Wasted $40 On (And What I Use Now)",
     "products": [{"asin": "B08XZV1H87", "name": "Rust-Proof Corner Shower Shelf (adhesive)", "price": "$22.99"}]},
    {"date": "2026-04-18", "title": "I Made My Living Room Look Twice as Expensive for $67", "ig": True,
     "products": [{"asin": "B09NXGKK3V", "name": "Waffle Knit Throw Blanket", "price": "$24.99"},
                  {"asin": "B08JFV6MXQ", "name": "Velvet Throw Pillow Covers (2-pack)", "price": "$18.99"},
                  {"asin": "B08RNX6Y8D", "name": "Faux Olive Tree with Ceramic Pot", "price": "$28.99"}]},
    {"date": "2026-04-19", "title": "Room by Room Ep 3: My Bathroom Cabinet Is Now Usable",
     "products": [{"asin": "B08CW3M5P4", "name": "Under-Sink Organizer with Adjustable Shelf", "price": "$19.99"},
                  {"asin": "B07D8CTHXF", "name": "Bathroom Storage Bins 3-pack", "price": "$14.99"}]},
    {"date": "2026-04-21", "title": "I Optimized My Morning Routine With 3 Amazon Products",
     "products": [{"asin": "B09N8P9H9K", "name": "Wall-Mounted Key and Phone Holder", "price": "$14.99"},
                  {"asin": "B07NNR4LX4", "name": "Handheld Electric Milk Frother", "price": "$8.99"},
                  {"asin": "B09JQRJ8C4", "name": "Entryway Catch-All Tray Organizer", "price": "$16.99"}]},
    {"date": "2026-04-23", "title": "I Tried Every Desk Organizer Style. This One Won.",
     "products": [{"asin": "B07WLGDRQ5", "name": "Bamboo Modular Desk Organizer Set", "price": "$34.99"}]},
    {"date": "2026-04-25", "title": "My Desk Setup Went From Chaos to Clean in 30 Minutes", "ig": True,
     "products": [{"asin": "B07Y9BKMYF", "name": "Cable Management Box (large)", "price": "$19.99"},
                  {"asin": "B09FBQR8XL", "name": "Monitor Stand with Storage Drawer", "price": "$39.99"},
                  {"asin": "B08F4YK8B7", "name": "Desktop Catch-All Organizer Tray", "price": "$14.99"}]},
    {"date": "2026-04-26", "title": "Room by Room Ep 4: The Bedroom Closet That Finally Makes Sense",
     "products": [{"asin": "B07FFXVDXG", "name": "Velvet Non-Slip Hangers (50-pack)", "price": "$19.99"},
                  {"asin": "B07X5JQPZM", "name": "Closet Shelf Dividers (6-pack)", "price": "$14.99"},
                  {"asin": "B08DC11C79", "name": "Hanging Closet Accessory Organizer", "price": "$16.99"}]},
    # ── Extension: 2026-04-27 → 2026-05-10. Reuses trans_001..trans_014 with
    # fresh hooks, products locked to verified-alive ASINs from the DM registry
    # (LINK / PILLOW / COVER / KETTLE / NIGHTLIGHT / SPONGE / STRIP / VACUUM /
    # PASTE / ROLLER) so every post drives the comment-to-DM funnel. After this
    # window, the cloud Content Engine + Reel Producer should be refilling
    # social/post_queue.json and the poster should switch to consuming that.
    {"date": "2026-04-27", "title": "The Under-Sink Cabinet I Avoided For 4 Years — $32 Fixed It",
     "video": 1,
     "products": [{"asin": "B01M0TS64K", "name": "Simple Houseware 2-Tier Sliding Basket Organizer", "price": "$31.99"}]},
    {"date": "2026-04-28", "title": "I Stopped Sleeping Wrong After I Bought This Pillow", "ig": True,
     "video": 2,
     "products": [{"asin": "B07YL7VD32", "name": "Eli & Elm Side Sleeper Pillow", "price": "$99.00"}]},
    {"date": "2026-04-29", "title": "My Couch Looked 10 Years Old. $39 Made It Look New.",
     "video": 3,
     "products": [{"asin": "B0B4SPP3ZN", "name": "Paulato Stretch Sofa Cover (waterproof)", "price": "$39.99"}]},
    # 2026-04-30: First DM-funnel reel using the new template engine + manual
    # render pipeline (Pexels b-roll + Amazon product shots + edge-tts + ffmpeg).
    # ig=True so it ships to IG (not just Saturday). caption_override carries the
    # "Comment LINK" CTA so the funnel actually fires.
    # Originally scheduled for 2026-04-29 but the cron there ran on the prior
    # commit before this entry landed; shifted to next slot to avoid double-post.
    {"date": "2026-04-30",
     "title": "I Had Four Years Of Bottles Falling On My Feet Every Morning",
     "ig": True,
     "video_file": "reel_2026-04-29_LINK.mp4",
     "caption_override": (
         "I had four years of bottles falling on my feet every morning.\n\n"
         "The cabinet under the kitchen sink was the place things went to die. "
         "Sponges, dish soap, an entire bottle of expensive olive oil I forgot I owned. "
         "Every morning I reached for paper towels and knocked over six things.\n\n"
         "I got a Simple Houseware 2-tier sliding basket — chrome wire, holds 18 lbs per shelf, "
         "and the front rack slides out independently of the back.\n\n"
         "Now I see everything. Sliding the front out doesn't disturb the back row. "
         "Haven't dropped a bottle in three weeks.\n\n"
         "Comment LINK and I'll reply with the link.\n"
         "Amazon affiliate — I earn a small commission at no extra cost to you.\n\n"
         "#amazonhomefinds #kitchenorganization #smallspacesolutions #undersinkstorage"
     ),
     "products": [{"asin": "B01M0TS64K", "name": "Simple Houseware 2-Tier Sliding Basket Organizer", "price": "$31.99"}]},
    {"date": "2026-05-01", "title": "The Hallway Light That Turns Itself On — Saved Our Toes",
     "video": 5,
     "products": [{"asin": "B08RRRX5P5", "name": "LED Motion Sensor Plug-In Night Light", "price": "$12.99"}]},
    {"date": "2026-05-02", "title": "I Tested Every Sponge. Only One Survived.", "ig": True,
     "video": 6,
     "products": [{"asin": "B07ZL2BFMP", "name": "Scrub Daddy Sponge", "price": "$4.49"}]},
    {"date": "2026-05-03", "title": "These LED Strips Made My Bedroom Feel Like a Hotel Suite",
     "video": 7,
     "products": [{"asin": "B099S9DXT7", "name": "Govee RGBIC LED Strip Lights (32.8ft)", "price": "$39.99"}]},
    {"date": "2026-05-04", "title": "Freezer Burn Cost Me $400 Last Year. Not Anymore.",
     "video": 8,
     "products": [{"asin": "B099NTSWD9", "name": "FoodSaver VS2150 Vacuum Sealing System", "price": "$129.99"}]},
    {"date": "2026-05-05", "title": "The $5 Paste That Cleaned My Stovetop in 30 Seconds",
     "video": 9,
     "products": [{"asin": "B00DU5SRIY", "name": "Stardrops The Pink Stuff Cleaning Paste", "price": "$5.97"}]},
    {"date": "2026-05-06", "title": "Pet Hair Was Everywhere — One Roller Fixed It", "ig": True,
     "video": 10,
     "products": [{"asin": "B00BAGTNAQ", "name": "ChomChom Pet Hair Roller", "price": "$24.95"}]},
    {"date": "2026-05-07", "title": "The Under-Sink Reorg That Doubled My Storage",
     "video": 11,
     "products": [{"asin": "B01M0TS64K", "name": "Simple Houseware 2-Tier Sliding Basket Organizer", "price": "$31.99"}]},
    {"date": "2026-05-08", "title": "Side Sleepers: This Is The Pillow That Fixed My Neck",
     "video": 12,
     "products": [{"asin": "B07YL7VD32", "name": "Eli & Elm Side Sleeper Pillow", "price": "$99.00"}]},
    {"date": "2026-05-09", "title": "Why Pet Owners Are Ditching Their Old Sofa Covers", "ig": True,
     "video": 13,
     "products": [{"asin": "B0B4SPP3ZN", "name": "Paulato Stretch Sofa Cover (waterproof)", "price": "$39.99"}]},
    {"date": "2026-05-10", "title": "The Kitchen Swap I Should've Made Years Ago",
     "video": 14,
     "products": [{"asin": "B08PP48979", "name": "Cosori Electric Kettle (no plastic contact)", "price": "$39.99"}]},
]

PAGES_BASE = "https://goldenhomeproject.com/videos/transformation"
PAGES_REELS_BASE = "https://goldenhomeproject.com/social/reels"
FB_PAGE_ID = "973754055831729"


GITHUB_REPO = os.environ.get("GITHUB_REPOSITORY", "GoldenHomeProject/golden-home-project")


def _url_ok(url, timeout=15):
    """True if `url` serves a real file right now."""
    try:
        r = requests.head(url, timeout=timeout, allow_redirects=True)
        return r.ok
    except requests.RequestException:
        return False


def pages_video_url(video_file, video_dir=None):
    """Resolve the public GitHub Pages URL for a daily-poster video.

    `video_dir == "reels"` -> social/reels/<file> (dynamic reel-producer output).
    Anything else -> videos/transformation/<file> (legacy APRIL_CALENDAR videos).
    """
    base = PAGES_REELS_BASE if video_dir == "reels" else PAGES_BASE
    url = f"{base}/{video_file}"
    # A video pushed by a workflow does not trigger the Pages deploy (GitHub does not
    # re-fire workflows for pushes made with GITHUB_TOKEN), so a freshly rendered reel
    # 404s on the custom domain until some later, unrelated push happens to redeploy.
    # Meta then fails the media container with a bare status_code: ERROR and the post
    # is silently skipped - which is what happened to Instagram on 2026-08-28 while
    # YouTube, which uploads the file directly, went out fine.
    # raw.githubusercontent serves straight from the repo the moment the push lands.
    if not _url_ok(url):
        raw = (f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/"
               f"{'social/reels' if video_dir == 'reels' else 'videos/transformation'}/"
               f"{video_file}")
        print(f"  [video] {url} not live yet -> using {raw}")
        return raw
    return url


def amazon(asin, tag, channel=None, date=None):
    """Build Amazon affiliate URL with per-channel ascsubtag for attribution.

    `channel` examples: "yt" (YouTube), "ig" (Instagram), "fb" (Facebook).
    Subtag format: ghp-<channel>-YYYYMMDD. When ANY revenue arrives in the
    Amazon Associates earnings report, we can read this subtag to know which
    channel produced it. Per CLAUDE_GHP_CEO.md parallel-tracks rule (2026-05-11):
    a piece of content that ships without a unique subtag does NOT count toward
    the parallel-channel test.
    """
    # Running Creator Connections product: Amazon's deeplink short URL (opens the app,
    # carries the campaignId the bonus is tracked on). See cc_links.py.
    cc = cc_links.campaign_link(asin)
    if cc:
        return cc
    # Per-channel tracking ID overrides the account default so Amazon's own
    # Tracking ID report separates YouTube from Instagram from Facebook.
    # Real tracking IDs on the live account (created 2026-10-11; FB shares IG's).
    CHANNEL_TAGS = {"yt": "ghpyoutube-20", "youtube": "ghpyoutube-20",
                    "ig": "ghpig-20", "instagram": "ghpig-20",
                    "fb": "ghpig-20", "facebook": "ghpig-20"}
    tag = CHANNEL_TAGS.get((channel or "").lower(), tag)
    url = f"https://www.amazon.com/dp/{asin}?tag={tag}"
    if channel:
        d = (date or datetime.now().strftime("%Y%m%d")).replace("-", "")
        url += f"&ascsubtag=ghp-{channel}-{d}"
    return url


def today_str():
    # Eastern date, not the runner's UTC date. GitHub starts the "noon" cron 3-7 h late;
    # the 11/09 run began 00:30 UTC on 11/10, so it posted 11/10's reel and the
    # Ian-approved WINDOW reel scheduled for 11/09 never went out.
    return datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")


def refresh_yt_token(token_path):
    with open(token_path) as f:
        t = json.load(f)
    required = {"token_uri", "client_id", "client_secret", "refresh_token"}
    missing = required - t.keys()
    if missing:
        raise RuntimeError(f"YT token JSON missing keys: {missing}")
    resp = requests.post(t["token_uri"], data={
        "client_id": t["client_id"], "client_secret": t["client_secret"],
        "refresh_token": t["refresh_token"], "grant_type": "refresh_token",
    }, timeout=30)
    result = resp.json()
    if "access_token" in result:
        t["token"] = result["access_token"]
        t["expiry"] = (datetime.now(timezone.utc) + timedelta(seconds=result.get("expires_in", 3600))).isoformat()
        with open(token_path, "w") as f:
            json.dump(t, f, indent=2)
        return t
    raise RuntimeError(f"Token refresh failed: {result}")


def deals_line(src):
    """Black Friday - Cyber Monday 2026: one line pointing at /r/deals (deals_page.py, every
    price drop we verified on today's chart). Empty outside Nov 25-30."""
    d = today_str()
    if not ("2026-11-25" <= d <= "2026-12-01"):
        return ""
    event = "Black Friday" if d < "2026-11-28" else "Cyber Monday"
    return f"🏷️ {event}: home deals we price-tracked ourselves → goldenhomeproject.com/r/deals?src={src}"


def price_tag(p):
    from brand import SHOW_BANDS, SHOW_PRICES
    price = str(p.get("price") or "")
    band = SHOW_BANDS and price.lower().startswith("under $")
    return f" — {price}" if price and (SHOW_PRICES or band) else ""


def build_description(title, products, tag, channel="yt"):
    lines = [title, ""]
    if deals_line("yt"):
        lines += [deals_line("yt"), ""]
    lines += ["🔥 SHOP THESE PRODUCTS:"]
    for i, p in enumerate(products):
        lines.append(f"#{i+1} {p['name']}{price_tag(p)}")
        lines.append(f"   ➡️ {amazon(p['asin'], tag, channel=channel)}")
    lines += [
        "", "Everything is linked above.",
        # Links in a Short's description are not tappable in the Shorts player; this page is.
        "🔗 Every product from our videos: goldenhomeproject.com/links.html?src=yt",
        "👉 Follow: @goldenhomeproject",
        "", "⚠️ As an Amazon Associate I earn from qualifying purchases.",
        "", "#amazonfinds #homedecor #homeorganization #roomtransformation #shorts",
    ]
    return "\n".join(lines)


def build_pin_comment(products, tag, channel="yt"):
    lines = ["📌 SHOP ALL PRODUCTS — Amazon links:\n"]
    symbols = "①②③④⑤"
    for i, p in enumerate(products[:5]):
        lines.append(f"{symbols[i]} {p['name']}{price_tag(p)}")
        lines.append(f"   🛒 {amazon(p['asin'], tag, channel=channel)}")
    lines += ["", "🏠 goldenhomeproject.com",
              "⚠️ Amazon Associate — qualifying purchases earn commission."]
    return "\n".join(lines)


def post_yt_short(video_path, title, description, pin_comment, yt_token, ai_person=False):
    token =yt_token.get("token") or yt_token.get("access_token")
    headers = {"Authorization": f"Bearer {token}"}

    metadata = {
        "snippet": {
            "title": title[:100],
            "description": description,
            "tags": ["amazonfinds", "homedecor", "homeorganization", "roomtransformation", "shorts"],
            "categoryId": "26",
        },
        "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
    }
    if ai_person:      # YouTube's "altered or synthetic content" answer: a realistic AI person
        metadata["status"]["containsSyntheticMedia"] = True
    init = requests.post(
        "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
        headers={**headers, "Content-Type": "application/json", "X-Upload-Content-Type": "video/mp4"},
        json=metadata, timeout=30,
    )
    if init.status_code != 200:
        print(f"  [YT] Init failed: {init.status_code} {init.text[:200]}")
        return None

    upload_url = init.headers["Location"]
    file_size = os.path.getsize(video_path)
    with open(video_path, "rb") as f:
        upload = requests.put(
            upload_url, data=f,
            headers={**headers, "Content-Type": "video/mp4", "Content-Length": str(file_size)},
            timeout=300,
        )

    result = upload.json()
    if "id" not in result:
        print(f"  [YT] Upload failed: {result}")
        return None

    video_id = result["id"]
    print(f"  [YT] ✓ https://youtube.com/shorts/{video_id}")

    time.sleep(8)
    cr = requests.post(
        "https://www.googleapis.com/youtube/v3/commentThreads?part=snippet",
        headers={**headers, "Content-Type": "application/json"},
        json={"snippet": {"videoId": video_id,
                          "topLevelComment": {"snippet": {"textOriginal": pin_comment}}}},
        timeout=30,
    )
    if "id" in cr.json():
        print(f"  [YT Comment] ✓ Affiliate links pinned")
    return video_id


def post_fb_page_video(video_file, title, description, meta_tokens, video_dir=None):
    """Post the daily reel as a video to the FB Page via Graph API.
    Uses file_url since GitHub Pages already hosts the .mp4 publicly.
    `video_file` is the bare filename (e.g. trans_003.mp4 or reel_2026-04-29_LINK.mp4).
    `video_dir == "reels"` routes the file_url at social/reels/ for dynamic reel-producer output."""
    token = meta_tokens["page_access_token"]
    video_url = pages_video_url(video_file, video_dir=video_dir)
    api = "https://graph.facebook.com/v21.0"

    resp = requests.post(f"{api}/{FB_PAGE_ID}/videos", data={
        "file_url": video_url,
        "title": title[:255],
        "description": description,
        "access_token": token,
    }, timeout=120)
    result = resp.json()
    if "id" in result:
        post_id = result["id"]
        print(f"  [FB] ✓ Video published: https://facebook.com/{post_id}")
        return post_id
    print(f"  [FB] ✗ {result}")
    return None


def post_ig_reel(video_file, caption, meta_tokens, video_dir=None):
    token = meta_tokens["page_access_token"]
    ig_id = meta_tokens["ig_business_account_id"]
    video_url = pages_video_url(video_file, video_dir=video_dir)
    api = "https://graph.facebook.com/v19.0"

    resp = requests.post(f"{api}/{ig_id}/media", data={
        "media_type": "REELS", "video_url": video_url,
        "caption": caption, "access_token": token,
    }, timeout=30)
    container = resp.json()
    if "id" not in container:
        print(f"  [IG] Container failed: {container}")
        return None

    status_code = None
    for _ in range(18):
        time.sleep(10)
        s = requests.get(f"{api}/{container['id']}",
                         params={"fields": "status_code", "access_token": token},
                         timeout=15).json()
        status_code = s.get("status_code")
        if status_code == "FINISHED":
            break
        if status_code == "ERROR":
            print(f"  [IG] Container processing failed: {s}")
            return None

    if status_code != "FINISHED":
        print(f"  [IG] Container never finished (last status: {status_code})")
        return None

    pub = requests.post(f"{api}/{ig_id}/media_publish",
                        data={"creation_id": container["id"], "access_token": token},
                        timeout=30)
    result = pub.json()
    if "id" in result:
        print(f"  [IG] ✓ Reel published: {result['id']}")
        return result["id"]
    print(f"  [IG] ✗ {result}")
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--yt-token", required=True)
    parser.add_argument("--meta-token", required=True)
    parser.add_argument("--associate-tag", default="goldenhomep0a-20")
    parser.add_argument("--date", default=None, help="Override date (YYYY-MM-DD)")
    parser.add_argument("--slot", default="noon", choices=("noon", "evening"),
                        help="evening = second daily post, schedule entries with slot=evening only")
    args = parser.parse_args()
    evening = args.slot == "evening"

    today = args.date or today_str()
    is_saturday = datetime.strptime(today, "%Y-%m-%d").weekday() == 5

    print(f"\n{'='*60}")
    print(f"GHP DAILY POSTER (GitHub Actions) — {today}")
    print(f"{'='*60}")

    # Find today's entry.
    # Priority: (1) APRIL_CALENDAR static entry, (2) dynamic reel-producer output
    # under automation/scripts/reel-<date>-NNN.json + social/reels/<...>.mp4.
    # The dynamic fallback fixes the 2026-05-12 "no_content_scheduled" bug — see
    # social/improvement_queue.md TOP PRIORITY 2026-05-13 — and keeps the YT half
    # of prediction #8 (parallel-channel attribution) testable.
    if evening:
        entry = pick_v2_entry(today, slot="evening")
        if not entry:
            print(f"  No evening reel due for {today}. Done.")
            sys.exit(0)
        source = "reel_v2"
    else:
        entry = next((e for e in APRIL_CALENDAR if e["date"] == today), None)
        source = "calendar"
    if not entry:
        entry = pick_v2_entry(today)
        source = "reel_v2" if entry else None
    # pick_dynamic_entry() (the stock-clip reels) is retired: Ian, 2026-12-22. Both slots now
    # come from evening_auto.py on the Pi through the schedule above.
    if not entry:
        # Loud, machine-visible warning so gaps in the content pipeline don't hide
        # behind a silent green GitHub Actions run.
        print(f"::warning title=No content available::No APRIL_CALENDAR entry and no "
              f"reel-producer output found for {today}. Calendar ends "
              f"{APRIL_CALENDAR[-1]['date']}; checked automation/scripts/reel-{today}-*.json.")
        print(f"  No content available for {today}. Done.")
        # Record the gap so engagement-monitor / humans can see the miss in repo.
        log_path = LOGS_DIR / f"gh_post_{today}.json"
        log_path.write_text(json.dumps({
            "date": today,
            "status": "no_content_available",
            "calendar_last_date": APRIL_CALENDAR[-1]["date"],
            "checked_dynamic_path": f"automation/scripts/reel-{today}-*.json",
        }, indent=2))
        sys.exit(0)

    # Video resolution priority:
    #   1. explicit `video_file` key (any filename, e.g. reel_YYYY-MM-DD_KW.mp4)
    #   2. explicit `video:` integer (recycle existing trans_NNN.mp4)
    #   3. fall back to 1-based position in calendar (legacy mapping)
    if entry.get("video_file"):
        video_file = entry["video_file"]
    else:
        video_index = entry.get("video") or (APRIL_CALENDAR.index(entry) + 1)
        video_file = f"trans_{video_index:03d}.mp4"
    video_dir = entry.get("video_dir")  # "reels" for dynamic entries; None = legacy
    video_path = (REELS_DIR if video_dir == "reels" else VIDEOS_DIR) / video_file

    title    = entry["title"]
    products = entry.get("products", [])
    tag      = args.associate_tag

    print(f"  Title:   {title}")
    print(f"  Video:   {video_file}")
    print(f"  Products: {len(products)}")

    if not video_path.exists():
        print(f"  ERROR: {video_path} not found. Commit videos to repo first.")
        sys.exit(1)

    yt_token     = refresh_yt_token(args.yt_token)
    with open(args.meta_token) as f:
        meta_tokens = json.load(f)

    # caption_override is the IG-only "Comment KEYWORD for the links" CTA (the DM funnel).
    # YouTube and Facebook have NO DM funnel, so their description must ALWAYS carry the
    # actual affiliate links — never let the IG CTA replace them there. IG still uses
    # caption_override for its own caption below.
    caption_override = entry.get("caption_override")
    description = build_description(title, products, tag, channel="yt")
    # CC BY 3.0 music beds need a credit (YouTube + Facebook use this description)
    import music_credit
    credit_needed = music_credit.needed(video_file, video_path)   # CC0-tagged renders need none
    if credit_needed:
        description = music_credit.add(description)
    pin_comment = build_pin_comment(products, tag, channel="yt")
    # 17% of Shorts views come from YouTube search, and those viewers type the product
    # ("throw pillow", "body restore shower steamers"), so the title carries its name too
    # (2026-12-28). 100 characters is YouTube's limit.
    pname = str((products[0] if products else {}).get("name") or "").strip()
    named = pname and pname != "Amazon Find" and pname.lower() not in title.lower()
    opts = [f"{title} {pname} #shorts #amazonfinds", f"{title} {pname} #shorts"] if named else []
    yt_title = next((t for t in opts if len(t) <= 100), f"{title} #shorts #amazonfinds")

    # Shorts descriptions aren't clickable, so the last ~2 s show the site address
    # (YouTube only; IG/FB fetch the original file by URL and have link-in-bio).
    # Any failure uploads the original unchanged.
    yt_file = video_path
    try:
        from end_card import add_end_card
        carded = Path("/tmp") / f"endcard_{video_path.name}"
        # It blurs the last 2 s, and with them the "AI-generated model" label the law requires.
        if not entry.get("ai_person") and add_end_card(video_path, carded):
            yt_file = carded
            print("  End card added.")
    except Exception as e:  # noqa: BLE001
        print(f"  End card skipped: {str(e)[:160]}")

    print(f"\n  Uploading to YouTube...")
    yt_id = post_yt_short(str(yt_file), yt_title, description, pin_comment, yt_token,
                          ai_person=bool(entry.get("ai_person")))

    # IG ships when entry opts in (`ig: True`). Saturday weekly cadence is the
    # default for the legacy calendar; DM-funnel reels override and post any day.
    ig_id = None
    if entry.get("ig") and (is_saturday or caption_override):
        print(f"\n  Posting to Instagram...")
        if caption_override:
            ig_caption = caption_override
        else:
            ig_caption = (
                f"{title} 🏠✨\n\n"
                + "\n".join(f"{i+1}️⃣ {p['name']}{price_tag(p)}" for i, p in enumerate(products))
                + "\n\nAll links in bio — goldenhomeproject.com 🔗\n\n"
                + "#amazonfinds #homedecor #homeorganization #roomtransformation"
            )
        # Instagram captions cannot carry links. Say exactly where the product is (2026-11-03:
        # "link in bio" led to a page with no product links at all).
        if "From our videos" not in ig_caption:
            note = "\n\n🔗 This product: tap the link in our bio → 'From our videos' at the top."
            i = ig_caption.find("\n#")
            ig_caption = ig_caption[:i] + note + ig_caption[i:] if i > 0 else ig_caption + note
        if deals_line("ig") and "/r/deals" not in ig_caption:
            note = "\n\n" + deals_line("ig")
            i = ig_caption.find("\n#")
            ig_caption = ig_caption[:i] + note + ig_caption[i:] if i > 0 else ig_caption + note
        if credit_needed:
            ig_caption = music_credit.add(ig_caption)
        ig_id = post_ig_reel(video_file, ig_caption, meta_tokens, video_dir=video_dir)

    print(f"\n  Posting to Facebook Page...")
    # Facebook links are tappable, so they get Facebook's own tracking ID; until
    # 2026-12-12 they reused the YouTube description and FB clicks counted as YouTube.
    fb_description = build_description(title, products, tag, channel="fb")
    fb_description = fb_description.replace("links.html?src=yt", "links.html?src=fb").replace(" #shorts", "")
    if credit_needed:
        fb_description = music_credit.add(fb_description)
    fb_id = post_fb_page_video(video_file, title, fb_description, meta_tokens, video_dir=video_dir)

    log = {"date": today, "title": title, "youtube": yt_id, "instagram": ig_id,
           "facebook": fb_id, "video": video_file,
           # The SCRIPT path, not the "calendar"/"reel_producer" label - this is what
           # already_posted_sources() reads to avoid shipping the same reel twice.
           "source": entry.get("source", source), "source_kind": source}
    stem = f"gh_post_{today}{'_evening' if evening else ''}"
    log_path = LOGS_DIR / f"{stem}.json"
    n = 2
    while log_path.exists():  # a catch-up run already posted today: never overwrite its record
        log_path = LOGS_DIR / f"{stem}_{n}.json"
        n += 1
    with open(log_path, "w") as f:
        json.dump(log, f, indent=2)

    print(f"\n  Log saved: {log_path}")
    print(f"  YouTube: {'✓ ' + yt_id if yt_id else '✗ failed'}")
    print(f"  Instagram: {'✓' if ig_id else 'skipped' if not is_saturday else '✗ failed'}")
    print(f"  Facebook: {'✓ ' + fb_id if fb_id else '✗ failed'}")


if __name__ == "__main__":
    main()

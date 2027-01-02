#!/usr/bin/env python3
"""GHP Pinterest pin generator — the traffic engine half of the strategy.

Why Pinterest (added 2026-05-30): home-organizing is Pinterest's #1 category,
faceless content is normal there, pins are evergreen + keyword-searchable
(behaves like SEO, not a feed), and it is fully automatable. It is the single
best-fit FREE traffic lever for this niche, and until now we only READ
Pinterest RSS for trend signals — we never posted.

Funnel: pin (2:3 vertical graphic) -> BLOG article (our conversion hub) when
one exists for the product, else straight to a monetizable /dp/ affiliate URL.
Driving to the blog builds first-party audience, shows multiple products per
visit, and keeps us inside Pinterest's affiliate-link guidelines.

This script only GENERATES pins + a queue. The actual posting happens on the
Pi via automation/post_pinterest.py (Playwright on the persistent Chromium
profile), mirroring send_ig_dm.py — because a logged-in Pinterest business
account is required and Pinterest, like Meta, blocks scripted sends from the
Mac Chrome MCP path.

Run (local seed):
    PEXELS_API_KEY=xxx CLAUDE_CODE_OAUTH_TOKEN=yyy \
        python3 automation/pinterest_pipeline.py --max 10
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib import parse, request

try:
    from PIL import Image, ImageEnhance, ImageDraw, ImageFilter, ImageFont
except ImportError:
    print("ERROR: Pillow not installed. pip install Pillow", file=sys.stderr)
    sys.exit(2)

sys.path.insert(0, str(Path(__file__).parent))
from affiliate_links import build_affiliate_url, BRAND_TAGS  # noqa: E402
from brand import SHOW_PRICES, price_band, scrub_prices  # noqa: E402
from agent_log import append_log_entry  # noqa: E402

PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", "").strip()
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _font(size: int, bold: bool = False):
    """Best-effort clean sans-serif across macOS / Linux (Pi + GH runners)."""
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold
        else "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def _wrap(draw, text: str, font, max_w: int) -> list[str]:
    """Greedy word wrap to fit within max_w."""
    lines, cur = [], ""
    for w in text.split():
        trial = (cur + " " + w).strip()
        if draw.textbbox((0, 0), trial, font=font)[2] <= max_w:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


# Words that make a photo unusable for a home-organization brand regardless of how
# well it matches the query. The Halloween pin on 2026-09-14 shipped a dark pub
# interior covered in Johnnie Walker and Dimple whisky barrel lids, because the only
# check was query-vs-product and the query was fine.
_UNSAFE_ALT = (
    "bar", "pub", "whisky", "whiskey", "bourbon", "beer", "wine", "cocktail",
    "alcohol", "liquor", "brewery", "nude", "naked", "lingerie", "bikini",
    "bathing", "bathtub", "shirtless", "cigarette", "smoking", "casino",
)

_ALT_STOP = {
    "a", "an", "the", "and", "with", "of", "in", "on", "for", "to", "featuring",
    "perfect", "beautiful", "beautifully", "stylish", "cozy", "elegant", "modern",
    "classic", "warm", "warmly", "soft", "scene", "view", "shot", "interior",
    "creating", "offering", "vertical", "horizontal", "image", "photo", "background",
}


def _singular(w: str) -> str:
    """Crude de-pluralisation so 'curtains' matches 'curtain'.

    Without this the defining-trait check rejected a genuinely good photo —
    "Inviting bedroom with glowing lamp, curtains, and wooden decor" — because the
    term list said "curtain" and set membership is exact.
    """
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("es") and not w.endswith("ses"):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def _alt_words(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z]+", (text or "").lower()):
        if len(w) > 3 and w not in _ALT_STOP:
            out.add(w)
            out.add(_singular(w))
    return out


# Some product words are DEFINING: if the product is a Halloween decoration, a photo
# whose description never mentions Halloween is the wrong photo, no matter how many
# generic words like "fireplace" and "decor" it shares. Each entry is
# (trigger terms found in the product, terms that satisfy it in the photo's alt).
#
# This exists because generic overlap was not enough. The whisky-bar photo scored 2
# on "fireplace" + "decor" against a Halloween spiderweb mantle scarf and would still
# have shipped.
_DEFINING = [
    (("halloween", "spooky", "spiderweb", "spider web"),
     ("halloween", "spooky", "pumpkin", "spider", "web", "bat", "ghost",
      "skeleton", "witch", "creepy", "haunted", "cobweb")),
    (("christmas", "xmas", "santa", "advent"),
     ("christmas", "xmas", "santa", "festive", "holiday", "wreath", "ornament",
      "tree", "stocking", "tinsel", "snow")),
    (("curtain", "drape", "blackout"),
     ("curtain", "drape", "blind", "window", "shade")),
    (("towel", "washcloth"), ("towel", "bath", "linen", "washcloth")),
    (("wreath",), ("wreath", "door", "garland", "festive")),
]


def _defining_ok(product_words: set, alt_words: set) -> bool:
    """False when the product has a defining trait the photo plainly lacks."""
    for triggers, satisfied_by in _DEFINING:
        if any(t in product_words for t in triggers):
            if not any(s in alt_words for s in satisfied_by):
                return False
    return True


def _pick_photo(photos: list, query: str, product: str = ""):
    """Choose the candidate whose OWN description matches, not just the query.

    Pexels returns an `alt` describing each photo and we were ignoring it, taking
    photos[0] blindly. That is how 'fireplace mantle halloween decor' returned a
    whisky bar whose alt read "a rustic fireplace with decor plates on the wall" —
    no Halloween in it anywhere. Checking the query against the product name is
    checking a proxy; the alt text describes the actual image.

    Returns (photo, alt, score) or (None, reason, 0) when nothing is usable, in
    which case the caller ships the clean branded card instead.
    """
    want = _alt_words(query) | _alt_words(product)
    if not want:
        return (photos[0] if photos else None), "", 1

    pw = _alt_words(product) | _alt_words(query)
    best, best_alt, best_score = None, "", 0
    for p in photos:
        alt = (p.get("alt") or "").strip()
        aw = _alt_words(alt)
        if any(u in aw for u in _UNSAFE_ALT):
            print(f"  [pexels] reject (brand-unsafe): {alt[:70]!r}")
            continue
        if not _defining_ok(pw, aw):
            print(f"  [pexels] reject (missing the defining trait): {alt[:70]!r}")
            continue
        score = len(want & aw)
        if score > best_score:
            best, best_alt, best_score = p, alt, score
    if best is None or best_score == 0:
        return None, "no candidate description matched the product", 0
    return best, best_alt, best_score


def fetch_pexels(query: str, out_path: Path, product: str = "") -> bool:
    """Portrait Pexels search -> save the best-MATCHING hit. Pexels 403s the default
    Python urllib UA, so we send a browser UA (verified 2026-05-29)."""
    if not PEXELS_API_KEY:
        print(f"  [pexels] no API key; gradient fallback for '{query}'")
        return False
    key_id = hashlib.sha256(PEXELS_API_KEY.encode()).hexdigest()[:8]
    print(f"  [pexels] key sha256[:8]={key_id}")
    url = (f"https://api.pexels.com/v1/search?query={parse.quote(query)}"
           f"&per_page=15&orientation=portrait&size=large")
    try:
        req = request.Request(url, headers={
            "Authorization": PEXELS_API_KEY, "User-Agent": _BROWSER_UA})
        with request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read())
    except Exception as e:
        print(f"  [pexels] search failed '{query}': {e}")
        return False
    photos = data.get("photos") or []
    if not photos:
        print(f"  [pexels] no results for '{query}'")
        return False
    # 2026-10-16 (Ian: "make the content better to engage users"). Three of the last
    # eight pins used the SAME striped-towel-on-a-hook photo, and a desk-file-organizer
    # pin showed a hand on a book. Now: a photo is used once, ever, and the best few
    # text-matched candidates are LOOKED AT before one is accepted.
    used = _photos_used()
    ranked = [r for r in _rank_photos(photos, query, product) if r[0].get("id") not in used]
    if not ranked:
        print(f"  [pexels] '{query}': no unused candidate matched — branded card instead")
        return False
    for chosen, alt, score in ranked[:3]:
        src = chosen.get("src", {}) or {}
        img_url = src.get("portrait") or src.get("large2x") or src.get("large") or src.get("original")
        if not img_url:
            continue
        try:
            with request.urlopen(request.Request(
                    img_url, headers={"User-Agent": "GHP-Pinterest/1.0"}), timeout=30) as r:
                out_path.write_bytes(r.read())
        except Exception as e:
            print(f"  [pexels] download failed '{query}': {e}")
            continue
        ok, note = _judge_photo(out_path, product or query)
        print(f"  [pexels] '{query}' #{chosen.get('id')} (match {score}): "
              f"{'OK' if ok else 'reject'} — {note}")
        if ok:
            _mark_photo_used(chosen.get("id"))
            return True
    try:
        out_path.unlink()
    except OSError:
        pass
    return False


PHOTOS_USED = Path.home() / ".ghp-engagement" / "pexels_photo_used.json"


def _photos_used() -> set:
    try:
        return set(json.loads(PHOTOS_USED.read_text()))
    except (OSError, ValueError):
        return set()


def _mark_photo_used(pid) -> None:
    if pid is None:
        return
    PHOTOS_USED.parent.mkdir(parents=True, exist_ok=True)
    PHOTOS_USED.write_text(json.dumps(sorted(_photos_used() | {pid})))


def _rank_photos(photos: list, query: str, product: str = "") -> list:
    """Every brand-safe candidate whose own description matches, best first."""
    want = _alt_words(query) | _alt_words(product)
    out = []
    for p in photos:
        alt = (p.get("alt") or "").strip()
        aw = _alt_words(alt)
        if any(u in aw for u in _UNSAFE_ALT) or not _defining_ok(want, aw):
            continue
        score = len(want & aw)
        if score > 0:
            out.append((p, alt, score))
    return sorted(out, key=lambda r: -r[2])


def _judge_photo(path: Path, subject: str) -> tuple[bool, str]:
    """One Claude look at the photo: the item is visible and it would stop a scroll.
    If the check itself cannot run, fall back to the text match (never block the run)."""
    try:
        from _claude_api import _load_token_file
        _load_token_file()
    except Exception:
        pass
    prompt = (
        f"Read the image file {path}. It may be used as the photo on a Pinterest pin for: "
        f"{subject}.\nReply with ONLY a JSON object: {{\"shows_item\": true/false — the kind "
        "of item named (or that item clearly in use) is visible and prominent, not an "
        "unrelated scene, AND it does not visibly contradict the name (a busy patterned or "
        "lace curtain for a clear/plain/white one, a different colour or material named in "
        "the title) and shows no nudity or suggestive imagery, even in prints; \"score\": 1-10 — how appealing, bright and save-worthy this is as "
        "a Pinterest home photo; \"note\": \"<10 words>\"}}")
    try:
        import subprocess as _sp
        out = _sp.run(["claude", "-p", "--allowedTools", "Read", "--max-turns", "3"],
                      input=prompt, capture_output=True, text=True, timeout=150).stdout
        m = re.search(r"\{.*\}", out, re.S)
        d = json.loads(m.group()) if m else None
    except Exception as e:  # noqa: BLE001
        d = None
        print(f"  [pexels] photo check unavailable ({e}); trusting the text match")
    if not d:
        return True, "unchecked"
    # 7 passed a photo its own note called "slightly busy/dim"; 8 = genuinely good.
    return bool(d.get("shows_item")) and int(d.get("score") or 0) >= 8, str(d.get("note"))[:70]

sys.path.insert(0, str(Path(__file__).resolve().parent))
from category_identity import dead_season_hit  # noqa: E402
from content_quality_gate import RATING, strip_ratings, fabrication_match  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SOCIAL = ROOT / "social"
REGISTRY_PATH = SOCIAL / "dm_keyword_registry.json"
PINS_DIR = SOCIAL / "pinterest"
QUEUE_PATH = SOCIAL / "pinterest_queue.json"
SITE = "https://goldenhomeproject.com"
RAW_GH_BASE = "https://goldenhomeproject.com"

# Pinterest standard pin is 2:3 (1000x1500).
PIN_W, PIN_H = 1000, 1500

# category token -> (board name, pexels query seed). First match wins, so
# order most-specific first.
BOARD_MAP = [
    ("under-sink", "Under-Sink Organization", "under sink storage"),
    ("closet", "Closet Organization Ideas", "organized closet shelves"),
    ("pantry", "Pantry Organization", "organized pantry shelves"),
    ("kitchen", "Kitchen Organization Ideas", "organized kitchen drawer"),
    ("bathroom", "Bathroom Storage Ideas", "tidy bathroom counter"),
    ("lazy-susan", "Cabinet Organization", "kitchen cabinet turntable"),
    ("shelf-liner", "Shelf & Drawer Liners", "neat lined kitchen drawer"),
    ("patio", "Outdoor & Patio", "cozy patio furniture set"),
    ("outdoor", "Outdoor & Patio", "tidy backyard patio"),
    ("storage", "Home Storage Solutions", "minimal storage baskets"),
    # Added 2026-09-02. Our ONLY sales were bathroom + bedroom textiles, and not one of
    # them matched a token above: a "Waffle Shower Curtain" contains no "bathroom", a
    # "Queen Sheet Set" no "storage". So 114 of 163 pins (70%) fell through to the
    # generic catch-all board. Pinterest uses board context as a relevance signal, so
    # dumping our best products into an undifferentiated board costs reach on exactly
    # the searches we can win.
    ("shower", "Bathroom Storage Ideas", "shower curtain bathroom"),
    ("curtain liner", "Bathroom Storage Ideas", "clean bathroom shower"),
    ("towel", "Bathroom Storage Ideas", "folded bath towels"),
    ("bath", "Bathroom Storage Ideas", "tidy bathroom counter"),
    # Bedroom textiles have no board yet — these route to the new board once it exists.
    # Until then post_pinterest falls back to the catch-all, which is the current
    # behaviour anyway, so this is safe to ship ahead of the board being created.
    ("mattress", "Bedroom Storage & Bedding", "made bed clean bedroom"),
    ("sheet set", "Bedroom Storage & Bedding", "crisp white bed sheets"),
    ("bedding", "Bedroom Storage & Bedding", "cozy made bed"),
    ("duvet", "Bedroom Storage & Bedding", "duvet cover bedroom"),
    ("comforter", "Bedroom Storage & Bedding", "comforter on bed"),
    ("pillow", "Bedroom Storage & Bedding", "pillows on made bed"),
    ("blackout", "Bedroom Storage & Bedding", "blackout curtains bedroom"),
]
DEFAULT_BOARD = ("Home Organization Finds", "minimal organized home")
# 2026-11-30: products from the whole-store Home & Kitchen charts (HydroJug, Stanley,
# Echo, air fryers) are not "organization ideas". Filing a tumbler there told Pinterest
# the pin was about the wrong search. They get their own board, matched on chart label.
TREND_BOARD = ("Amazon Home Finds", "amazon home finds")
TREND_CHARTS = {"top home", "top kitchen", "new home", "movers"}
# 2026-12-12: products from the other Amazon departments (chart_scan DEPARTMENTS) were
# filed on home boards (acne patches on "Home Organization Finds"). One board per
# department, created on the account the same day; names are plain search phrases.
DEPT_BOARDS = {
    "top beauty": ("Amazon Beauty Finds", "amazon beauty finds"),
    "top electronics": ("Cool Tech Gadgets", "cool tech gadgets"),
    "top video games": ("Cool Tech Gadgets", "cool tech gadgets"),
    "top toys": ("Toy Gift Ideas", "toy gift ideas"),
    "top baby": ("Baby Must Haves", "baby must haves"),
    "top fashion": ("Amazon Fashion Finds", "amazon fashion finds"),
    "top sports": ("Workout Essentials", "workout essentials"),
    "top pet supplies": ("Pet Products", "pet products"),
    "top tools": ("Home Improvement Tools", "home improvement tools"),
}


def chart_category(asin: str = "", name: str = "") -> str:
    """The chart label a product was found on today (chart_now.json), by ASIN or name."""
    try:
        items = json.loads((SOCIAL / "chart_now.json").read_text()).get("items", [])
    except (OSError, ValueError):
        return ""
    for it in items:
        if (asin and it.get("asin") == asin) or (name and it.get("name") == name):
            return it.get("category") or ""
    return ""

# ---------------------------------------------------------------- gift lane
# Added 2026-09-30. From October to Christmas the highest-intent home searches on
# Pinterest are gift searches ("gifts under $25", "hostess gift", "stocking stuffers"),
# and GHP had zero gift pins. A gift pin is a new angle on a product we may already
# have pinned, so it is allowed once per product even if the product was pinned before.
GIFT_BOARD = ("Gifts Under $25 for the Home", "wrapped gift cozy home")
GIFT_MAX_PRICE = 25.0
GIFT_MIN_REVIEWS = 2000
# Things people actually give. An under-sink rack is not a gift; a throw blanket is.
GIFT_WORDS = ("throw", "blanket", "towel", "kettle", "pitcher", "candle", "diffuser",
              "lazy susan", "turntable", "sheet set", "pillowcase", "mug", "night light",
              "spice", "jar", "tray", "basket", "coaster", "vase", "frame", "slipper",
              "robe", "tumbler", "string light", "wreath")


def gift_share(now: datetime) -> int:
    """1 gift pin in every N, by season; 0 = gift lane off."""
    md = (now.month, now.day)
    if (10, 1) <= md <= (10, 31):
        return 3
    if (11, 1) <= md <= (12, 20):
        return 2
    return 0


GIFT_SCORES = Path.home() / ".ghp-engagement" / "giftability.json"


def giftability(entries: list) -> dict:
    """ASIN -> 1-10 "would someone buy this as a gift for another person". Cached per ASIN,
    so each product is scored once; one Claude call scores everything new in a batch.
    If scoring is unavailable, returns the cache only — unscored products wait."""
    try:
        cache = json.loads(GIFT_SCORES.read_text())
    except (OSError, ValueError):
        cache = {}
    todo = [e for e in entries if e.get("asin") and e["asin"] not in cache][:60]
    if todo:
        listing = "\n".join(f"{e['asin']}: {str(e.get('product_name',''))[:90]} ({e.get('verified_price','')})"
                            for e in todo)
        prompt = ("Score each product 1-10 for how likely people are to BUY IT AS A GIFT for "
                  "someone else (holiday, hostess, stocking stuffer, housewarming). Cozy, "
                  "personal, pretty or treat-yourself items score high; hardware, cleaning "
                  "supplies, liners, hooks, utility organizers and refills score low.\n"
                  f"{listing}\n\nReply with ONLY a JSON object mapping ASIN to score.")
        try:
            from _claude_api import call_claude_json
            got = call_claude_json(prompt, max_turns=2, timeout=180) or {}
            cache.update({k: int(v) for k, v in got.items() if str(v).isdigit()})
            GIFT_SCORES.parent.mkdir(parents=True, exist_ok=True)
            GIFT_SCORES.write_text(json.dumps(cache, indent=1))
            print(f"  [gift] scored {len(got)} new products for giftability")
        except Exception as e:  # noqa: BLE001
            print(f"  [gift] giftability scoring unavailable ({e}); using cached scores only")
    return cache


def gift_eligible(e: dict) -> bool:
    blob = (str(e.get("product_name", "")) + " " + " ".join(e.get("categories") or [])).lower()
    if e.get("status") != "live" or not any(w in blob for w in GIFT_WORDS):
        return False
    # Consumables and chores are not gifts: "pitcher" matched Brita replacement
    # filters and "towel" matched microfiber cleaning cloths.
    if any(w in blob for w in ("filter", "replacement", "refill", "cleaning", "cloth",
                               "insert", "liner", "protector", "trash", "toilet")):
        return False
    m = re.search(r"[\d,]+\.\d{2}", str(e.get("verified_price") or ""))
    s = re.search(r"\d+(?:\.\d+)?", str(e.get("verified_stars") or ""))
    r = re.search(r"[\d,]+", str(e.get("verified_reviews") or ""))
    return bool(m and 5 <= float(m.group().replace(",", "")) <= GIFT_MAX_PRICE
                and s and float(s.group()) >= 4.5
                and r and int(r.group().replace(",", "")) >= GIFT_MIN_REVIEWS)


def load_json(p: Path, default):
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            return default
    return default


def chart_now(max_age_days: int = 3) -> list[dict]:
    """social/chart_now.json if fresh: proven products on today's charts, best rank first."""
    try:
        d = json.loads((SOCIAL / "chart_now.json").read_text())
        age = datetime.now(timezone.utc) - datetime.fromisoformat(d["captured_at"])
        if age.days > max_age_days:
            return []
        # Whole-store charts and Movers first (2026-11-30): rank 1 on the blackout-curtain
        # sub-chart is not the same thing as rank 1 in all of Home & Kitchen.
        return sorted(d.get("items") or [],
                      key=lambda x: (x.get("source") not in ("top", "movers"),
                                     x.get("rank") or 99, -(x.get("reviews") or 0)))
    except (OSError, ValueError, KeyError):
        return []


def trending_entries(days: int = 21) -> list[dict]:
    """Products from the daily trending scrape, shaped like registry entries.

    Pinterest went silent 2026-08-03..08-07 because the vetted registry is a FIXED pool:
    once every ASIN in it has been pinned, `already_queued` skips them all and the
    generator emits 0 new pins forever. The queue read "46 total, 0 unposted" while the
    poster logged "queue empty" every day.

    social/trending_picks_<date>.json is refreshed daily by trending_daily.py with
    products scraped off Amazon's live best-seller charts and price/rating verified at
    scrape time, so it is a renewing supply of pinnable, genuinely-selling products.
    Marked status="live" because that verification is what the gate exists to prove.
    """
    out = []
    # Freshest first: today's all-category chart scan (chart_scan.py, 2026-10-20).
    for it in chart_now():
        out.append({
            "asin": it["asin"], "product_name": it.get("name") or "",
            "categories": ["home", it.get("category") or ""], "status": "live",
            "verified_price": it.get("price"), "verified_stars": str(it.get("rating") or ""),
            "verified_reviews": it.get("reviews"), "added_at": "chart",
        })
    for path in sorted(SOCIAL.glob("trending_picks_*.json"), reverse=True)[:days]:
        try:
            data = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        picks = data if isinstance(data, list) else data.get("picks", [])
        for pk in picks:
            asin = (pk.get("asin") or "").strip()
            if not asin:
                continue
            out.append({
                "asin": asin,
                "product_name": pk.get("title") or pk.get("name") or "",
                "categories": [c for c in [pk.get("cat_group"), pk.get("cat_label")] if c],
                "status": "live",
                "verified_price": pk.get("price"),
                "verified_stars": str(pk.get("rating") or ""),
                "verified_reviews": pk.get("reviews"),
                "source": "trending",
            })
    return out


DROPS: dict = {}


def _last_minute_title(title: str, gift: bool) -> str:
    """Dec 10-20 gift pins lead with "Last-Minute Gift Idea", a phrase people search that
    week. Framing only: no delivery promise (we can't verify one per product)."""
    now = datetime.now()
    if not gift or not (now.month == 12 and 10 <= now.day <= 20) or "last" in title.lower():
        return title
    rest = title.split(":", 1)[1].strip() if ":" in title else title
    return "Last-Minute Gift Idea: " + _fit(rest, 98 - len("Last-Minute Gift Idea: "))


def _drop_title(title: str, drop: dict | None) -> str:
    """Front-load a REAL, observed price drop. Never invent or round it up."""
    if not drop or not SHOW_PRICES:      # "price drop" claims are price tracking: policy 2(y)
        return title
    # Exact prices go stale and Associates only allows current ones; say it in a band.
    prefix = f"Price drop, now {price_band(drop['now']).lower()}: "
    # Budget what is left of the ~100 char line and trim the subject on a WORD
    # boundary. Without this the prefix pushed real titles past the limit and they
    # were sliced mid-word: "...Cooling Silk-Like Pillow Covers with En" and
    # "...Toilet Plunger with Hideaway Holder Cad".
    return prefix + _fit(title, max(20, 98 - len(prefix)))


def _drop_desc(desc: str, drop: dict | None) -> str:
    if not drop or not SHOW_PRICES:
        return desc
    # No exact prices in copy (they go stale; Associates requires current prices).
    if drop.get("basis") == "pre-sale median":
        note = (f"Tracked daily: about {drop['pct']:.0f}% below its typical early-November "
                f"price. Amazon prices move, so check the live listing. ")
    elif drop.get("basis") == "14-day median":
        note = (f"Tracked daily: about {drop['pct']:.0f}% below its typical price over the "
                f"past two weeks. Amazon prices move, so check the live listing. ")
    else:
        note = (f"Tracked daily: about {drop['pct']:.0f}% lower than on {drop['observed_from']}. "
                f"Amazon prices move, so check the live listing. ")
    return note + desc


def _blocked_product(name: str) -> str | None:
    """Apply the SAME standards the trending engine enforces.

    Pinterest had no product filter at all, so it queued Lysol spray and Terro ant
    traps — consumables and pest control on a home-ORGANIZATION brand, the categories
    trending_daily explicitly blocks. One bar for what we promote, not one per channel.
    """
    try:
        from trending_daily import COMMODITY_BLOCK, OFF_BRAND_BLOCK, TITLE_HEAD_CHARS
    except Exception:  # noqa: BLE001 — never let a filter import stop the pipeline
        return None
    head = (name or "")[:TITLE_HEAD_CHARS]
    if COMMODITY_BLOCK.search(head):
        return "commodity/consumable"
    if OFF_BRAND_BLOCK.search(head):
        return "off-brand (health/beauty)"
    if re.search(r"\b(ant|roach|insect|pest|rodent|mouse|bug)\s*(bait|trap|killer|spray)", head, re.I):
        return "pest control"
    return None


def price_drops_map() -> dict:
    """asin -> observed drop, from our own dated snapshots (automation/price_drops.py).

    A verified "was $13.99, now $10.99" is the highest buyer-intent hook we can honestly
    make, and it is the one thing on this site a competitor cannot reproduce with an AI
    prompt — it comes from price history we scraped ourselves, day after day. Research on
    the 2026 core updates is explicit that replicable content is what gets demoted.
    """
    path = SOCIAL / "price_drops.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return {}
    return {d["asin"]: d for d in data.get("drops", []) if d.get("asin")}


def registry_entries(reg: dict) -> list[dict]:
    seen, out = set(), []
    # Registry first (DM-funnel entries convert best), then the renewing trending pool.
    for e in (list(reg.get("entries", [])) + list(reg.get("vetted", []))
              + trending_entries()):
        a = (e.get("asin") or "").strip()
        if a and a not in seen:
            seen.add(a)
            out.append(e)
    return out


def board_for(entry: dict) -> tuple[str, str]:
    cats = [c.lower() for c in (entry.get("categories") or [])]
    name = (entry.get("product_name") or "").lower()
    # Callers that only pass a name (generate_format_pins): look the department up on
    # today's charts, for the department boards only (home routing is unchanged).
    dept = cats or [chart_category(entry.get("asin") or "", entry.get("product_name") or "").lower()]
    for c in dept:
        if c in DEPT_BOARDS:
            return DEPT_BOARDS[c]
    # any "top <department>" chart (chart_scan WHOLE_STORE, 2026-12-09) is a trend pick too
    if TREND_CHARTS & set(cats) or any(c.startswith("top ") for c in cats):
        return TREND_BOARD
    # 2026-11-29: Amazon titles list every use after the product type ("Moving Bags ...
    # for Clothes, Bedding, Pantry"), so a list-order match filed moving bags under
    # Pantry Organization. Category tokens still win; in the name, the EARLIEST token
    # (the product type comes first in Amazon titles) wins, list order breaks ties.
    for token, board, q in BOARD_MAP:
        if token in cats:
            return board, q
    hits = [(name.find(t.replace("-", " ")), i) for i, (t, _b, _q) in enumerate(BOARD_MAP)
            if t.replace("-", " ") in name]
    if hits:
        _pos, i = min(hits)
        return BOARD_MAP[i][1], BOARD_MAP[i][2]
    return DEFAULT_BOARD


def _hub_containing(asin: str) -> str | None:
    """The evergreen hub page that ACTUALLY lists this ASIN right now, if any.

    Pinterest best practice (and Pinterest's own preference) is to send traffic to a
    content page rather than straight to a merchant link: the reader gets comparison
    context before deciding, and the click builds signals for a site that currently has
    almost no visitors at all.

    The containment check is the honest part. Sending someone who tapped a food-scale pin
    to a page that does not show that food scale is bait-and-switch — it wastes the click
    and it is exactly the kind of thing that gets a Pinterest account limited. So we only
    route to a hub that genuinely features the product, and fall back to the direct
    affiliate link otherwise.
    """
    posts = ROOT / "blog" / "posts"
    if not posts.exists():
        return None
    for page in sorted(posts.glob("best-*.html")):
        try:
            if asin in page.read_text():
                return f"{SITE}/blog/posts/{page.name}"
        except OSError:
            continue
    return None


def blog_url_for(entry: dict) -> str | None:
    """Prefer an on-site page that really features this product, else None."""
    for u in entry.get("used_in") or []:
        if "blog/posts/" in u and u.endswith(".html"):
            return f"{SITE}/{u.lstrip('/')}"
    return _hub_containing((entry.get("asin") or "").strip())


# Fallback image hooks per board — used only when Claude is unavailable, so
# a down LLM still produces a benefit-led pin (not just the product name).
_BOARD_HOOK = {
    "Under-Sink Organization": "Reclaim Your Cabinet Space",
    "Closet Organization Ideas": "A Closet That Stays Tidy",
    "Pantry Organization": "Finally Find Everything",
    "Kitchen Organization Ideas": "Tame the Kitchen Chaos",
    "Bathroom Storage Ideas": "Clear the Counter Clutter",
    "Cabinet Organization": "No More Digging in Cabinets",
    "Shelf & Drawer Liners": "Protect Every Shelf",
    "Outdoor & Patio": "Make the Patio Yours",
    "Home Storage Solutions": "Storage That Works",
    "Home Organization Finds": "The Find Worth Sharing",
    "Amazon Home Finds": "Everyone's Buying This",
    "Gifts Under $25 for the Home": "A Gift They'll Actually Use",
}


def _short_name(name: str, limit: int = 58) -> str:
    """Trim a brand-heavy Amazon title to a clean pin subject.

    Cuts at the first comma or parenthetical so we never leave a dangling
    "(chrome" fragment, then trims to `limit` ON A WORD BOUNDARY. The old version
    sliced at a fixed character count and produced titles like
    "…Counter Organizer and Stor…: Bathroom Storage" — a word cut in half, in the
    single most important line for Pinterest search.
    """
    n = name.split(",")[0].split(" (")[0].strip().rstrip("(-– ")
    if len(n) <= limit:
        return n
    cut = n[:limit]
    if " " in cut:
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip(" -–|:") + "…"


# Long-tail phrases people actually type into Pinterest search, per board. Pinterest
# ranks on how well a pin matches SEARCH INTENT, and titles were previously the raw
# Amazon product name — nobody searches "Kitchen Timer 2 Pack - Loud Digital Count
# Up/Down Timers for Cooking, Kids & Classroom". Leading with the phrase gives the
# algorithm the signal it ranks on; the product specifics follow it.
_BOARD_SEARCH = {
    "Under-Sink Organization":    "under sink organization",
    "Closet Organization Ideas":  "closet organization ideas",
    "Pantry Organization":        "pantry organization ideas",
    "Kitchen Organization Ideas": "kitchen organization ideas",
    "Bathroom Storage Ideas":     "small bathroom storage ideas",
    "Cabinet Organization":       "kitchen cabinet organization",
    "Shelf & Drawer Liners":      "shelf liner ideas",
    "Outdoor & Patio":            "porch and patio decor",
    "Home Storage Solutions":     "home storage solutions",
    "Home Organization Finds":    "home organization ideas",
    "Amazon Home Finds":          "amazon home finds",
    "Bedroom Storage & Bedding":  "bedroom storage ideas",
    "Gifts Under $25 for the Home": "gift ideas under $25",
}


# 2026-11-29 (Pinterest SEO guidance: the title must match the content). One phrase per
# board put "Bedroom Storage Ideas:" on a mattress protector and on blackout curtains,
# and "Small Bathroom Storage Ideas:" on towels. For textiles the product decides the
# phrase. First match on the product name wins.
_PRODUCT_PHRASE = [
    ("blackout", "blackout curtains for bedroom"),
    ("shower curtain", "shower curtain ideas"),
    ("shower caddy", "shower organization ideas"),
    ("mattress", "bedroom essentials"),
    ("sheet set", "bed sheet sets"),
    ("duvet", "cozy bedding ideas"),
    ("comforter", "cozy bedding ideas"),
    ("pillow", "cozy bedroom ideas"),
    ("towel", "bath towel ideas"),
]


def _search_phrase(board: str, name: str = "") -> str:
    if name and board != GIFT_BOARD[0]:
        low = name.lower()
        for token, phrase in _PRODUCT_PHRASE:
            if token in low:
                return phrase
    return _BOARD_SEARCH.get(board, board.replace(" Ideas", "").replace(" Finds", "").lower())




_BRAND_STOP = {"usa", "inc", "co", "ltd", "brand", "official", "home", "the"}


def _strip_brand(name: str) -> str:
    """Drop a leading brand token so the specifics get the characters.

    Amazon titles open with the brand — "NICETOWN Black Out Curtains", "OCATO 200\"
    Halloween Decorations", "IRIS USA 6-Pack". Nobody searches the brand, and on a
    ~100 character line those are the most expensive words on the pin.

    Only strips when the token looks brand-like (ALL CAPS, or CamelCase, or followed
    by more than two remaining words) so a genuine product word is never eaten.
    """
    parts = name.split()
    if len(parts) < 3:
        return name
    first = parts[0].strip('"\u201c\u201d')
    # ALL-CAPS only. An earlier version also stripped any Capitalised token, which
    # ate the product noun itself: "Toothbrush Holders for Bathroom Counter Organizer"
    # became "Holders for Bathroom Counter Organizer". Amazon writes brands in caps
    # (NICETOWN, OCATO, IRIS) and products in title case, so caps is the honest signal.
    looks_brand = first.isupper() and len(first) > 2 and first.lower() not in _BRAND_STOP
    if not looks_brand:
        return name
    rest = parts[1:]
    # "IRIS USA 6-Pack" — drop a trailing corporate token too.
    if rest and rest[0].lower().strip(".,") in _BRAND_STOP:
        rest = rest[1:]
    return " ".join(rest) if len(rest) >= 2 else name


def _dedupe_against(subject: str, phrase: str) -> str:
    """Drop words from `subject` that the search phrase already says.

    Without this, "Small Bathroom Storage Ideas: Toothbrush Holders for Bathroom
    Counter Organizer" says "bathroom" twice in one line.
    """
    have = {w.lower().strip(".,|") for w in phrase.split()}
    out, seen = [], set()
    for w in subject.split():
        k = w.lower().strip(".,|")
        if k in have and k in seen:
            continue
        if k in have:
            seen.add(k)
        out.append(w)
    return " ".join(out)

def _fit(text: str, limit: int) -> str:
    """Trim to `limit` on a word boundary — never mid-word."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if " " in cut:
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip(" -–|:,")


def template_copy(entry: dict, board: str) -> dict:
    """Deterministic, search-led copy. Used whenever Claude is unavailable.

    Two things this must NOT do, both of which the previous version did:

    * Fabricate experience. It hardcoded "is the {topic} upgrade I wish I'd found
      sooner" into every description. Nobody here used these products, and because it
      was in the TEMPLATE it shipped on every pin the fallback produced — it was not
      Claude inventing it. It also meant that once the fabrication gate was wired into
      the pin path, the template fallback could never pass it.
    * Cut words in half. The title was f"{name}: {board}"[:100], a hard character
      slice on the line Pinterest ranks.

    Structure is search phrase first, product specifics second, evidence third.
    """
    name = _short_name(entry.get("product_name", "this organizer"), limit=52)
    price = str(entry.get("verified_price") or "").strip() if SHOW_PRICES else ""
    stars = revs = ""      # never Amazon ratings: Program Policies 2(t), see content_quality_gate.RATING
    phrase = _search_phrase(board, entry.get("product_name") or "")

    # SEARCH PHRASE FIRST, then what makes this pin specific. Pinterest ranks on how
    # well the title matches search intent and truncates around 100 characters, so the
    # phrase has to be at the front where it cannot be cut off. Leading with the Amazon
    # product name spent those characters on brand tokens nobody searches — "NICETOWN",
    # "OCATO", "IRIS USA".
    subject = _strip_brand(name)
    subject = _dedupe_against(subject, phrase)
    title = f"{phrase.title()}: {subject}" if subject else phrase.title()
    if price and len(title) + len(price) + 3 <= 95:
        title = f"{title} — {price}"
    title = _fit(title, 95)

    # Description: keyword-rich and factual. Ratings and review counts are the only
    # evidence we have and the only evidence we claim.
    bits = [f"{name} for {phrase}."]
    if stars and revs:
        try:
            bits.append(f"Rated {stars}\u2605 across {int(revs):,} reviews"
                        f"{(' · ' + price) if price else ''}.")
        except (TypeError, ValueError):
            bits.append(f"Rated {stars}\u2605{(' · ' + price) if price else ''}.")
    elif price:
        bits.append(f"Listed at {price}.")
    bits.append("Prices were accurate when this was published and change often.")
    bits.append("Tap through for the current listing.")
    bits.append("Amazon affiliate link — we may earn a commission at no extra cost to you.")
    desc = _fit(" ".join(bits), 480)

    return {
        "title": title,
        "description": desc,
        "overlay_hook": _BOARD_HOOK.get(board, "An Organizing Win"),
        "pexels_query": "",  # filled by board seed
    }


def claude_copy(entry: dict, board: str) -> dict | None:
    """SEO pin copy via the Claude CLI (subscription, not an API key).
    Returns None on any failure so the caller falls back to templates."""
    try:
        from _claude_api import call_claude_json
    except Exception:
        return None
    product = entry.get("product_name", "")
    cats = ", ".join(entry.get("categories") or [])
    price = entry.get("verified_price", "") if SHOW_PRICES else "never mention price"
    prompt = f"""You write Pinterest pin copy for Golden Home Project, a home
organizing affiliate brand. Pinterest is a SEARCH engine — titles and
descriptions must be keyword-rich and helpful, never clickbait.

Product: {product}
Board: {board}
Categories: {cats}
Price: {price}

Return STRICT JSON:
{{
  "title": "<pin title, <=90 chars. START with the long-tail SEARCH PHRASE someone would type into Pinterest (e.g. 'Small Bathroom Storage Ideas', 'Closet Organization Ideas', 'Bedroom Storage Ideas'), then a colon, then what makes THIS product specific. Pinterest ranks on search-intent match and truncates around 100 chars, so the phrase must come first. Do NOT open with the brand name — nobody searches 'NICETOWN' or 'IRIS USA'. Never end mid-word.>",
  "description": "<200-450 chars, keyword-rich, genuinely useful, one soft CTA to tap through, END with: 'Amazon affiliate — small commission at no extra cost to you.' NEVER claim first-hand experience: no 'I wish I'd found this sooner', no 'I use this daily', no 'changed my life'. We have not handled these products. State the measurable specs. NEVER mention star ratings, reviews or review counts (Amazon forbids it).>",
  "overlay_hook": "<<=6 words for the image text overlay, punchy benefit>",
  "pexels_query": "<2-4 word concrete photo search matching the product context>"
}}

HONESTY RULE — NON-NEGOTIABLE (docs/BRAND_VOICE.md). Nobody here owns or has used this
product. NEVER write "I tried", "I bought", "my kitchen/closet", or any invented anecdote
or personal result. Write in second person or plain description, from the verifiable facts
only: stated specs. Never ratings, reviews or what reviewers say.
The pin photo is a stock photo or a generic room, NOT this exact item: never write
"this one", "shown", "pictured" or "in the photo". Frame the space or problem, then the
product type.

VOICE (revised 2026-08-26). GHP is the desk that reads Amazon's best-seller charts daily
and keeps the prices — not a person telling a story about their home. Lead with something
only we can say: a real constraint (renting, no
drilling, a shared dorm bathroom), or what the chart actually shows. One falsifiable
detail beats ten adjectives: "holds 18 lbs per shelf" over "sturdy". No hype words, no
exclamation marks, no ALL CAPS."""
    try:
        # max_turns=1 made the model fail with "Reached max turns (1)" and silently
        # fall back to the generic template — 9 recent pins shipped with canned copy
        # instead of anything specific to the product, which is the whole point of
        # writing per-pin. Give it room to finish, and more tokens for the longer
        # keyword-rich description Pinterest rewards.
        # The voice/honesty guidance lengthened this prompt; at 3 turns it started failing
        # with "Reached max turns" and silently falling back to the template again.
        out = call_claude_json(prompt, max_tokens=2000, max_turns=6, timeout=240)
    except Exception as e:
        print(f"  [claude] copy failed ({e}); using template")
        return None
    if not isinstance(out, dict) or not out.get("title") or not out.get("description"):
        return None
    return out


def _vgrad(top, bottom, w, h) -> Image.Image:
    img = Image.new("RGB", (w, h), top)
    px = img.load()
    for y in range(h):
        t = y / (h - 1)
        px_row = (
            int(top[0] * (1 - t) + bottom[0] * t),
            int(top[1] * (1 - t) + bottom[1] * t),
            int(top[2] * (1 - t) + bottom[2] * t),
        )
        for x in range(w):
            px[x, y] = px_row
    return img


def _product_photo_query(product_name: str, fallback: str) -> str:
    """A photo search built from THIS product, not its board.

    A pin for "DDMY Adhesive Wall Hooks" shipped with a stock photo of a wooden clothes
    hanger, because the query came from the board ("organized closet shelves") rather than
    the product. The pin then showed that photo above the product name and price, which
    reads as "this is the item" — misleading, and it wastes the click when the buyer lands
    on something else.
    """
    name = re.sub(r"[^a-z0-9 ]", " ", (product_name or "").lower())
    words = [w for w in name.split() if len(w) > 2]
    # Brand tokens lead Amazon titles and mean nothing to a photo library.
    stop = {"the", "for", "with", "and", "pack", "set", "pcs", "piece", "inch", "max",
            "heavy", "duty", "large", "small", "clear", "black", "white", "adhesive",
            "premium", "upgraded", "multi", "size", "count"}
    nouns = [w for w in words[1:] if w not in stop][:3]
    return " ".join(nouns) if len(nouns) >= 2 else fallback


def _photo_matches_product(query: str, product_name: str) -> bool:
    """Does the chosen photo query plausibly depict this product?"""
    q = {w for w in re.findall(r"[a-z]+", (query or "").lower()) if len(w) > 2}
    n = {w for w in re.findall(r"[a-z]+", (product_name or "").lower()) if len(w) > 2}
    return bool(q & n)


def scene_pin_image(context: str, out_path: Path, seed: int) -> bool:
    """AI fallback when no real photo fits: an empty room for the product's space.

    Was product_pin_image(), which had FLUX render the product itself. Marketing dept
    (2026-10-18): a generated "product in a room" implies we are showing the real item,
    and FLUX has never seen the SKU. Generic rooms are fine; product renders are not.
    Real stock photos of the item stay first; this only runs when none is usable.
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from reel_producer import flux_scene
    except Exception as e:
        print(f"  [pin-img] FLUX unavailable ({e})")
        return False
    return flux_scene(context, out_path, seed=seed)


def _claude_text(prompt: str, tools: bool = False, timeout: int = 150) -> str:
    try:
        from _claude_api import _load_token_file
        _load_token_file()
    except Exception:
        pass
    import subprocess as _sp
    cmd = ["claude", "-p", "--max-turns", "5"] + (["--allowedTools", "Read"] if tools else [])
    try:
        return _sp.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout).stdout
    except Exception as e:  # noqa: BLE001
        print(f"  [claude] unavailable ({str(e)[:60]})")
        return ""


def _listing_photo_url(asin: str) -> str | None:
    """The real listing photo's ADDRESS for an ASIN, as recorded by chart_scan
    (chart_now.json "img") or in social/creator_connections.json. None if unknown."""
    if not asin:
        return None
    for f, key in (("chart_now.json", "items"), ("creator_connections.json", "campaigns")):
        try:
            for it in json.loads((SOCIAL / f).read_text()).get(key, []):
                u = it.get("img") or ""
                if it.get("asin") == asin and re.match(
                        r"https://(m\.media-amazon\.com|images-na\.ssl-images-amazon\.com)/images/I/", u):
                    return u
        except (OSError, ValueError, AttributeError):
            continue
    return None


def _fetch_listing_photo(asin: str) -> Path | None:
    """Listing photo into RAM (/dev/shm) for the accuracy check ONLY. Amazon's photo is
    never stored in the repo, never edited and never shown: the caller deletes it as soon
    as the check is done. (2026-12-11: title-only renders could be the wrong product --
    "Extra Large Moving Bags" came out looking like a small cooler bag.)"""
    url = _listing_photo_url(asin)
    if not url:
        return None
    import tempfile
    try:
        with request.urlopen(request.Request(
                url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as r:
            data = r.read()
        if len(data) < 2000:
            return None
        fd, p = tempfile.mkstemp(suffix=".jpg", prefix="ghp-ref-",
                                 dir="/dev/shm" if Path("/dev/shm").is_dir() else None)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return Path(p)
    except Exception as e:  # noqa: BLE001
        print(f"  [ai-product] listing photo unavailable for {asin} ({str(e)[:60]})")
        return None


# A product whose photo failed the listing check is left alone for two weeks (2026-12-26). The same
# dozen best-sellers were redrawn and rejected every morning, which used up the image allowance.
PHOTO_REJECTS = Path.home() / ".ghp-engagement" / "photo_rejects.json"
REJECT_DAYS = 14
# 2027-01-01: 45 of the 50 best-earning products were resting here, so the picker was down to
# curtains (9 of 13 pins with a known type in two weeks). A 90-130 word description drew two of
# them right (yoga blocks, a bath rug) that had failed every time, so everything gets another go.
DETAIL_SINCE = "2027-01-02"
KIND_REST_DAYS = 5          # one pin of each product type (curtains, rugs...) every five days


def photo_blocked(asin: str) -> str:
    """Why no AI photo should be tried for this product right now, or ''."""
    # ai_photo_block: seen by eye to come out as the wrong object, and able to fool the judge.
    if asin and asin in (load_json(SOCIAL / "ai_photo_block.json", {}) or {}).get("asins", {}):
        return "on ai_photo_block.json (the model draws it wrong)"
    at = str(((load_json(PHOTO_REJECTS, {}) or {}).get(asin or "") or {}).get("at", ""))
    cut = (datetime.now(timezone.utc) - timedelta(days=REJECT_DAYS)).strftime("%Y-%m-%d")
    cut = max(cut, DETAIL_SINCE)      # older failures were drawn from a 45-word description
    return f"photo rejected {at}, resting {REJECT_DAYS} days" if at and at >= cut else ""


def _remember_reject(asin: str, note: str) -> None:
    # Only a judged mismatch counts, never an outage.
    if not asin or "match " not in note or "render failed" in note or "unchecked" in note:
        return
    try:
        d = load_json(PHOTO_REJECTS, {}) or {}
        d[asin] = {"at": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "why": note[:300]}
        tmp = PHOTO_REJECTS.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, indent=1))
        tmp.replace(PHOTO_REJECTS)
    except OSError as e:
        print(f"  [ai-product] could not save the reject list ({e})")


def product_pin_ai(name: str, board: str, out_path: Path,
                   size: tuple[int, int] = (1024, 1280),   # 1280x1280 until 12/26: a third dearer, no sharper
                   allow_dev: bool = True, asin: str = "") -> tuple[bool, str]:
    why = photo_blocked(asin)
    if why:
        return False, why
    ref = _fetch_listing_photo(asin)
    if asin and not ref:
        time.sleep(3)                 # usually a timeout
        ref = _fetch_listing_photo(asin)
        if not ref:                   # callers throw an unmatched photo away, so do not pay for one
            return False, "no listing photo to compare with, not rendered"
    try:
        ok, note = _product_pin_ai(name, board, out_path, size, allow_dev, ref)
    finally:
        if ref:
            ref.unlink(missing_ok=True)
    if not ok:
        _remember_reject(asin, note)
    return ok, note


def shopper_words(name: str, band: str = "") -> dict | None:
    """All of a pin's words written together, about the product itself.

    12/29: the board supplied the topic, so a sheet set went out as "Bedroom storage ideas: Deep
    Pocket Sheet Set Organizing" and a bath rug as "Small Bathroom Storage Ideas". Returns kicker,
    headline, title, description, or None (caller keeps the old words)."""
    facts = f"price band: {band}" if band else ""
    ask = (f"Amazon listing title: {name}\nOther facts: {facts or 'none'}\n\nWrite the words for one Pinterest pin a "
           "shopper would stop for and understand at a glance. Use ONLY the facts above. Never call something storage or "
           "organizing unless it stores or organizes things. No brand names, no hype, no first-hand claims, no promised "
           "results, no season or holiday unless the title says so. Reply ONLY JSON:\n"
           '{"kicker": "2-3 words, the plain product type people search for, e.g. Bath Rugs",\n'
           ' "headline": "3-7 words, natural English a person would say, names the product and its most useful stated '
           'feature, e.g. A Soft Bath Rug That Dries Fast. No price.",\n'
           ' "title": "35-85 chars, opens with the words a shopper would type for this product, then its useful specifics, no price",\n'
           ' "description": "180-380 chars, 2-3 plain sentences: what it is, who or what it suits, its stated specs. '
           'Never mention ratings or reviews. Ends exactly: Amazon affiliate link, we may earn a commission at no extra cost to you."}')
    fact_nums = set(re.findall(r"\d+", re.sub(r"(?<=\d),(?=\d)", "", f"{name} {facts}")))
    why = ""
    for _ in range(2):
        m = re.search(r"\{.*\}", _claude_text(ask + why), re.S)
        try:
            w = {k: re.sub(r"\s+", " ", str(json.loads(m.group())[k])).strip()
                 for k in ("kicker", "headline", "title", "description")} if m else None
        except (ValueError, KeyError, TypeError):
            w = None
        if not w:
            continue
        text = " ".join(w.values())
        extra = set(re.findall(r"\d+", re.sub(r"(?<=\d),(?=\d)", "", text))) - fact_nums
        store = re.search(r"\b(storage|organi[sz]\w*)\b", text, re.I) and not re.search(
            r"storage|organi[sz]|\bbins?\b|basket|shel(f|ves)|rack|hanger|holder|caddy|drawer|hook|box|tote", name, re.I)
        bad = (f"numbers not in the facts: {sorted(extra)}" if extra else "it is not a storage product" if store else
               "first-hand claim" if fabrication_match(text) else
               "mentions ratings or reviews" if RATING.search(text) else
               "length" if not (2 < len(w["headline"].split()) <= 8 and len(w["kicker"].split()) <= 4
                                and 25 <= len(w["title"]) <= 95 and 120 <= len(w["description"]) <= 430) else
               "price in headline or title" if "$" in w["headline"] + w["title"] else "")
        if not bad:
            return w
        why = f"\n\nYour last try was refused: {bad}."
    return None


_IN_PLACE = re.compile(r"(?<!baking )(?<!cookie )\b(?:sheets?|comforters?|duvets?|quilts?|coverlets?|bedspreads?|mattress(?:es)?|"
                       r"bed skirts?|curtains?|drapes?|shower liners?|bedding)\b(?!\s+(?:clips?|rods?|rings?|hooks?|holders?))", re.I)


def _still_looks(name: str) -> tuple[str, ...]:
    """Curtains and bedding never get the cut-out look: 12/30 a black curtain went live with a
    chair-shaped bite missing, because the photo passed every check and the cut-out came after.
    Nor do rugs and mats: cut off their floor they stand on one corner in mid-air (2027-01-01)."""
    import studio
    flat = re.search(r"\brugs?\b|\bmats?\b|\brunner\b", name, re.I)
    return tuple(L for L in studio.STILL_LAYOUTS if L != "spotlight" or not (flat or _IN_PLACE.search(name)))


_KINDS = re.compile(r"curtain liner|curtain|\brug|bath mat|yoga|exercise mat|hamper|humidifier|heater|lunch (?:bag|box)|blender|"
                    r"skillet|food storage|blanket|sheet|pillow|comforter|duvet|quilt|slipper|towel|hanger|"
                    r"dumbbell|lamp|candle|organizer|\bbin|basket|shel(?:f|ves)|hook|mirror|clock|vase|tray|mug|tumbler|bottle", re.I)


def product_kind(name: str) -> str:
    """Plain product type from a listing title, for keeping a day's pins varied."""
    m = _KINDS.search(name or "")
    return m.group().lower() if m else ""


def _finished_ok(img: Path) -> tuple[bool, str]:
    """Last look at the finished design itself (every other check only sees the photo)."""
    m = re.search(r"\{.*\}", _claude_text(
        f"Read the image file {img.resolve()}. It is a finished shopping post, about to be published. Judge it at "
        "phone size as a picky art director. Reject ONLY for a fault an ordinary person would notice: the product is "
        "cut badly (a piece missing, ragged or chopped edge, stray scraps), the product is mostly hidden or cropped so "
        "you cannot tell what it is, words overlap each other, run off the edge or cannot be read, or the headline "
        "names something the picture plainly does not show. Also reject: words that promise blackout, darkness or "
        "blocked light while bright daylight comes through a gap or past the curtain, and a second, different product "
        "of the same type beside it, so a shopper cannot tell which one is for sale. Taste is not a fault. Reply ONLY JSON: "
        '{"ok": true/false, "why": "<12 words>"}', tools=True), re.S)
    try:
        v = json.loads(m.group()) if m else {}
    except ValueError:
        v = {}
    if "ok" not in v:
        return True, "unchecked"
    print(f"  [finished] {'ok' if v['ok'] is True else 'REJECT'}: {str(v.get('why'))[:120]}")
    return v["ok"] is True, str(v.get("why"))[:120]


def _product_pin_ai(name: str, board: str, out_path: Path, size: tuple[int, int],
                    allow_dev: bool, ref: Path | None) -> tuple[bool, str]:
    """AI lifestyle photo WITH the product as the hero (Ian, 2026-11-30).

    "ai generated photos are fine, its the world we live in now ... you can create the
    high quality image". The old rule (AI rooms only, never the product) produced pins
    with no product in them: 4,455 views across 172 pins, 0 saves, 2 clicks.

    Claude turns the listing title into a plain visual description (shape, colour,
    material, parts; no brand, nothing the title does not say) so the render looks like
    the item, FLUX.2 renders it, and a second Claude pass rejects anything where the
    product is not clearly the subject, or that has people or lettering.
    """
    look = (f"Read the image file {ref}: it is the real product's listing photo. Describe "
            "what THAT product actually looks like (type, shape, proportions, colour, "
            "material, visible parts), using the title only to name it. " if ref else
            "Use only what the title says or what such a product plainly looks like. ")
    out = _claude_text(
        "Amazon listing title:\n" + name + "\n\nDescribe this product in 80-120 words for a "
        "photo generator that has never seen it and must draw it exactly. In this order: what it is and its "
        "outline and proportions (how many times taller or longer than wide); every part, where it sits and "
        "how it joins the next; where each colour is; surface texture and which way stripes, ribs or seams run; "
        "straps or handles (how many, where attached, how they hang); how many pieces are in the picture "
        "(write 'exactly two', and for a big multipack a few pieces in use, each clearly separate with a gap). "
        "Say only what IS there, never what is missing. No people or body parts, even if the listing shows some. "
        + look + "No brand names, no logos, no text on the "
        "product. Separately, a fitting setting in a home (max 15 words). Reply as "
        "JSON: {\"product\": \"...\", \"setting\": \"...\"}", tools=bool(ref))
    m = re.search(r"\{.*\}", out, re.S)
    try:
        d = json.loads(m.group()) if m else {}
    except ValueError:
        d = {}
    desc, setting = str(d.get("product") or "").strip(), str(d.get("setting") or "").strip()
    if not desc:
        return False, "no description"
    import random as _r
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from reel_producer import cf_flux2
    except Exception as e:  # noqa: BLE001
        return False, f"flux-2 unavailable ({e})"
    # klein-4b costs ~104 neurons a render vs ~3,750 for flux-2-dev (free tier: 10,000/day),
    # so it gets two tries; dev is the last resort. Every render is judged before use.
    notes, fix = [], ""
    # allow_dev=False for reels: they render at 03:30, before the 06:10 pins, and one dev
    # render is over a third of the day's free quota.
    for model in ("flux-2-klein-4b", "flux-2-klein-4b") + (("flux-2-dev",) if allow_dev else ()):
        light = _r.choice(["soft morning window light", "warm golden-hour light",
                           "bright natural daylight", "cozy warm evening lamp light"])
        # Shot variety (Ian 2026-12-02: "mix it up"): every render was the same window-lit
        # countertop with a succulent. Rotate the kind of photograph, not just the light.
        shot = _r.choices([
            f"Professional lifestyle product photograph for a magazine. Setting: "
            f"{setting or 'a styled, modern home'}. {light}, shallow depth of field, styled "
            "with a few tasteful props",
            f"Clean studio product photograph on a seamless {_r.choice(['warm sand', 'soft sage', 'pale blush', 'light grey', 'cream'])} "
            "paper backdrop, soft diffused studio lighting, gentle contact shadow, minimal",
            f"Overhead flat-lay product photograph on {_r.choice(['light oak', 'white marble', 'natural linen', 'warm walnut'])}, "
            "neatly styled with two or three small complementary props, soft even daylight",
            f"Cosy holiday lifestyle product photograph. Setting: {setting or 'a warm living room'}, "
            "styled with subtle seasonal touches (a pine sprig, warm fairy-light bokeh in the "
            "background), warm evening light, shallow depth of field",
        ], weights=[4, 3, 2, 2 if (datetime.now().month, datetime.now().day) <= (12, 24)
                    and datetime.now().month >= 11 else 0])[0]
        # Bedding, curtains and liners only make sense in place: 12/28 gave a comforter floating
        # on a studio backdrop and a doll-sized shower liner laid flat on linen.
        if _IN_PLACE.search(name):
            shot = (f"Professional lifestyle photograph for a home magazine. Setting: {setting or 'a real, lived-in home'}. "
                    f"{light}. The product is full size and in place: bedding made up on a complete bed, curtains and "
                    "liners hanging full length from their rod")
        # Tall photos carry the reel headline up top (full_reel.py): keep that part empty.
        place = ("in the LOWER HALF of the tall vertical frame, fully visible, with a plain, "
                 "uncluttered, softly blurred background filling the whole top 45% of the frame"
                 if size[1] > size[0] * 1.4 else "in the centre of the frame, fully visible")
        prompt = (f"{shot}: {desc} The product is the sharp hero subject {place}. "
                  f"It is set up the way it is really used. {fix}Photorealistic, high detail. "
                  "No text, no logos, no lettering, no labels, no people, no hands, no faces.")
        # Render larger than the pin's photo area (1000x1030) so it is downscaled, never
        # stretched (Ian: "make sure they are good high resolution"). klein at 1280x1280
        # is ~234 neurons; dev stays 1024 because it is billed per step.
        w, h = size if model != "flux-2-dev" else (1024, round(1024 * size[1] / size[0]))
        if not cf_flux2(prompt, out_path, width=w, height=h, model=model):
            notes.append(f"{model}: render failed")
            continue
        ok, note = _judge_product(out_path, desc, ref)
        notes.append(f"{model}: {note}")
        if ok:
            return True, notes[-1]
        if ref and "unchecked" not in note:    # tell the next try what was wrong with this one
            m = re.search(r"(?:inspector REJECT|second look DIFFERENT): (.*)", note, re.S)
            fix = _fix_line(desc, m.group(1) if m else note)
    return False, " | ".join(notes)


def _fix_line(desc: str, why: str) -> str:
    """The last render's faults, turned into what the product must look like (the image model
    draws whatever it is told NOT to draw, so only positives go in the prompt)."""
    out = _claude_text(f"A computer-made photo of this product was rejected.\nProduct: {desc}\nFaults: {why}\n"
                       "Write ONE sentence (max 30 words) saying what the product MUST look like so the next picture "
                       "is right. Only positive physical description of the real product: never name the fault, never "
                       "use no/not/without, no brands. Reply with the sentence only.").strip()
    return out.splitlines()[-1].strip().rstrip(".") + ". " if out and len(out) < 400 else ""


def _judge_product(out_path: Path, desc: str, ref: Path | None = None) -> tuple[bool, str]:
    """With the listing photo (ref), the render must also MATCH the real product: same kind
    of item, shape, proportions, key parts and colour (match 8+/10). Without one, the old
    title-description check only.

    7+ until 2026-12-23: penguin-shaped hand warmers scored 8 and a bottle with an invented side
    handle scored 9 ("no handle on real one"). Listing the differences first fixes that."""
    cmp = (f"Then read the image file {ref}: the REAL product's listing photo. A shopper "
           "who sees the first image and clicks through must get what they saw. Compare part by "
           "part: outline, lid, handle, spout, straw, buttons, legs, number of pieces. "
           "\"differs\": every part the FIRST image adds, drops or shapes differently from the real "
           "product, [] if none (ignore background, props, angle, lighting, logos, packaging, and a "
           "lid or door simply being open); "
           "\"match\": 1-10 how closely the product in the FIRST image matches the real one "
           "(same type of item, shape, proportions, size cues, key parts, colour; ignore "
           "background, lighting, branding and packaging). A main part that is added, missing or a "
           "clearly different shape means match 5 or lower; " if ref else "")
    j = _claude_text(
        f"Read the image file {out_path}. It should be a product photo of: {desc}\n{cmp}"
        "Reply with ONLY JSON: {\"product\": true/false - that product is clearly the main "
        "subject and fully visible; \"people\": true/false - any person, face, hand or body "
        "part; \"broken\": true/false - any part of the product looks fused, melted, tangled, "
        "impossible or could not work if it were real (hangers growing out of each other, a handle "
        "joined to nothing); look closely where parts meet or repeat; \"misuse\": true/false - shown used wrongly or doing something it cannot do (a "
        "burning wick under a candle warmer, an item that would fall or spill); \"text\": true/false - any letters, logos, labels or numbers, "
        "including garbled digits on a screen; \"score\": 1-10 "
        "how real, appealing and click-worthy it looks; "
        + ("\"differs\": [\"...\"]; \"match\": 1-10; " if ref else "") + "\"note\": \"<10 words>\"}", tools=True)
    m = re.search(r"\{.*\}", j, re.S)
    try:
        v = json.loads(m.group()) if m else None
    except ValueError:
        v = None
    if not v:
        return False, "unchecked"
    ok = (v.get("product") and not v.get("people") and not v.get("text") and not v.get("misuse")
          and not v.get("broken")               # fused hangers scored 9/10, 2026-12-26
          and int(v.get("score") or 0) >= 8)     # 7 until 2026-12-22: let a garbled display through
    note = f"{'BROKEN ' if v.get('broken') else ''}{v.get('score')}/10 {str(v.get('note'))[:60]}"
    if ref:
        ok = ok and int(v.get("match") or 0) >= 8
        note = f"match {v.get('match')}/10, differs {str(v.get('differs') or 'none')[:110]}, " + note
    else:
        note = "no listing photo, " + note
    if ok and ref:      # second, blind look: the first pass knows the description and is lenient
        ok, why = _same_product(out_path, ref)
        note += f"; second look {'same' if ok else 'DIFFERENT'}: {why}"
        if not ok and why != "unchecked" and not _real_difference(out_path, ref, why):
            ok = True
            note += " (looked again: not a real difference)"
    if ok and ref:      # last: a slow part-by-part inspection (both looks passed fused hangers 12/27)
        ok, why = _inspect_product(out_path, ref)
        note += f"; inspector {'publish' if ok else 'REJECT'}: {why}"
    return bool(ok), note


def _real_difference(render: Path, ref: Path, claim: str) -> bool:
    """Is the blind look's complaint true? It works from two written descriptions, and on 2027-01-01
    it turned a faint pressed-in brand name into "recessed finger-grip holes" three times running.
    Anything but a clear "false" keeps the rejection."""
    out = _claude_text(
        f"Image 1: {render.resolve()}\nImage 2: {ref}\nRead both files. Image 1 is our picture of a product, image 2 is "
        f"the shop's photo of it. Someone who never saw them side by side claims this difference: \"{claim}\"\n"
        "Look closely at that exact spot in BOTH images. \"real\" is false only if the claimed part is not "
        "actually there (a shadow, a printed or pressed-in brand mark, a crease), or both products have it and it just shows "
        "differently because the item is turned or cropped another way. It is true if a shopper would see "
        "a different product when the box arrives. Reply ONLY JSON: {\"see\": \"<what is really there, 15 words>\", "
        "\"real\": true/false}", tools=True)
    m = re.search(r"\{.*\}", out, re.S)
    try:
        return json.loads(m.group()).get("real") is not False if m else True
    except ValueError:
        return True


def _inspect_product(render: Path, ref: Path) -> tuple[bool, str]:
    """Part-by-part inspection of our picture against the shop's photo, on the strongest model.

    12/27: the two checks above passed all three of that day's posts (hangers melted together
    with no bottom bar, sheets with the wrong pillowcases, a dark olive tumbler for a pale sage
    one). This one caught every one of them and passed the clean curtain photo."""
    q = (f"Image 1: {render.resolve()}\nImage 2: {ref}\nRead both files. Image 1 is OUR computer-made "
         "picture, image 2 is the shop's photo of the real product. You are the last quality inspector and "
         "we lose the customer if a bad picture gets through. Look at image 1 slowly, part by part.\n"
         "Physical mistakes: count and trace repeated parts (hangers, slats, legs, folds). Is each one separate "
         "and complete, with every part the real one has (a hanger's bottom bar)? Does anything melt into its "
         "neighbour, bend or float? Does the product pass through something solid (a curtain that goes "
         "behind a tub's rim and comes out in front of its side)? That is serious, even though it involves the background.\n"
         "Mismatch: missing or added parts (bands, rims, hems, piping, bars), a different kind of item (a duvet "
         "instead of a sheet, a fuzzy blanket instead of a smooth one), or a colour a shopper would call by another "
         "name (dark olive instead of pale mint). A slightly lighter, darker, warmer or cooler version of the same "
         "colour, or a slightly coarser or finer weave, is always \"small\": photos of the real thing vary that much.\n"
         "Ignore background, props, angle, lighting, logos, packaging, colour swatches and number of units shown.\n"
         "Grade each one: \"serious\" = an ordinary shopper would see it on a phone, or would feel misled when the "
         "box arrives; \"small\" = only an inspector zooming in would notice. Reply ONLY JSON, short phrases: "
         "{\"verdict\":\"publish\"|\"reject\",\"serious\":[\"...\"],\"small\":[\"...\"]}. verdict is reject if "
         "serious is not empty, otherwise publish.")
    for _ in range(2):
        try:
            out = subprocess.run(["claude", "-p", "--model", "opus", "--max-turns", "12", "--allowedTools", "Read"],
                                 input=q, capture_output=True, text=True, timeout=180).stdout
            v = json.loads(re.search(r"\{.*\}", out, re.S).group())
        except Exception:  # noqa: BLE001  timeout, no JSON
            continue
        bad = [str(x) for x in v.get("serious") or []]
        return v.get("verdict") == "publish" and not bad, "; ".join(bad)[:300] or "none"
    return False, "unchecked"


_SKETCH = ("Read the image file {f}. Describe ONLY the main product, as a parts list for a police sketch: outline "
           "and proportions, every colour and where it is, trim or piping, lid, handle (material, shape), straw or "
           "spout, panels or frame, printed pictures or patterns, number of pieces. Say 'none' for handle, straw, "
           "trim when absent. Ignore background, props, words and logos. Max 90 words.")


def _same_product(render: Path, ref: Path) -> tuple[bool, str]:
    """Would a shopper get what the picture shows? Each photo is described on its own, then only
    the two descriptions are compared.

    Until 2026-12-24 one call saw both photos and talked itself into a match ("identical coral
    piping" on a plain white duvet). Tested on ten photos judged by eye: 5 of 5 bad ones caught."""
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(2) as ex:
        ours, real = ex.map(lambda p: _claude_text(_SKETCH.format(f=p), tools=True).strip(), (render, ref))
    if not ours or not real:
        return False, "unchecked"
    out = _claude_text(
        "Two people described a product from two photos without seeing each other's photo.\nA (our picture): "
        + ours + "\n\nB (the shop's photo): " + real + "\n\nList every PHYSICAL difference a buyer would notice on "
        "delivery: a part, trim, colour, pattern, handle, straw, lid or shape that one has and the other lacks. "
        "Ignore angle, folding, lighting, wording, box/packaging, and things merely not "
        "mentioned. A lighter, darker or duller shade of the same basic colour is minor; blue vs green is major. Reply ONLY JSON: {\"major\": [\"...\"], \"minor\": [\"...\"], \"same\": true/false} - same is "
        "false if there is any major difference.")
    m = re.search(r"\{.*\}", out, re.S)
    try:
        v = json.loads(m.group()) if m else {}
    except ValueError:
        v = {}
    return v.get("same") is True and not v.get("major"), str((v.get("major") or ["none" if v else "unchecked"])[0])[:110]


def _judge_scene(path: Path) -> tuple[bool, str]:
    """AI room check: no people, no fake text, reads as a real, save-worthy photo."""
    try:
        from _claude_api import _load_token_file
        _load_token_file()
    except Exception:
        pass
    prompt = (
        f"Read the image file {path}. It is an AI-generated room photo for a Pinterest pin.\n"
        "Reply with ONLY a JSON object: {\"people\": true/false - any person, face, hand "
        "or body part; \"text\": true/false - any letters, signs, labels or screens with "
        "content; \"score\": 1-10 - how real, bright and save-worthy it looks; "
        "\"note\": \"<10 words>\"}")
    try:
        import subprocess as _sp
        out = _sp.run(["claude", "-p", "--allowedTools", "Read", "--max-turns", "3"],
                      input=prompt, capture_output=True, text=True, timeout=150).stdout
        m = re.search(r"\{.*\}", out, re.S)
        d = json.loads(m.group()) if m else None
    except Exception as e:  # noqa: BLE001
        d = None
        print(f"  [ai-scene] check unavailable ({e})")
    if not d:   # unlike stock photos, an unchecked AI image never ships
        return False, "unchecked"
    ok = not d.get("people") and not d.get("text") and int(d.get("score") or 0) >= 7
    return ok, str(d.get("note"))[:70]


# A stock photo is never the exact ASIN, and an AI room has no product in it at all, so
# copy must not point at the picture as if it were the item (marketing dept, 2026-10-18).
_POINTS_AT_PHOTO = re.compile(
    r"\b(this one|shown( here| above| below)?|pictured|in the (photo|picture|image)|as seen)\b", re.I)


def compose_pin(bg_path: Path | None, overlay_hook: str, subtitle: str,
                price: str, board: str = "") -> Image.Image:
    """One 1000x1500 vertical pin, rendered by product_pin.

    The previous implementation set all three text elements CENTRED on top of the
    photo behind a gradient scrim. On a real pin the headline landed across pillows,
    a hanging lamp, dangling cords and a wall outlet — unreadable and visibly
    amateur next to our own collage pins, which give type a band of its own.

    product_pin applies the collage's design language to a single product: cream
    header band, kicker with a gold square, left-aligned editorial headline, gold
    rule, the photo as a rounded card, price chip, matching footer. The band height
    is measured from the text so a short headline yields a bigger picture.
    """
    from product_pin import render_product_pin
    kicker = _search_phrase(board, subtitle) if board else ""
    updated = datetime.now(timezone.utc).strftime("Updated %B %Y")
    return render_product_pin(
        headline=overlay_hook or subtitle,
        product_name=subtitle,
        price=price or "",
        photo=bg_path,
        kicker=kicker,
        updated=updated,
    )


def queue_ig_editorial(photo: Path, headline: str, subline: str, asin: str, name: str,
                       title: str, desc: str) -> bool:
    """The day's first editorial pin, re-laid at Instagram 4:5 and put FIRST in the IG queue.

    Ian, 2026-11-30: apply the Canva-quality look to Instagram. The IG poster (Actions,
    22:00 UTC) posts the first ready entry of social/post_queue.json, so one product post a
    day. It is listed on the link-in-bio page via social/ig_format_posts.json
    (build_video_links.py), which is where the caption sends people.
    """
    import studio
    out = SOCIAL / "instagram" / f"ig-editorial-{datetime.now():%Y-%m-%d}-{asin}.jpg"
    png = out.with_suffix(".png")
    out.parent.mkdir(parents=True, exist_ok=True)
    # Even (UTC ordinal) days: a VIDEO post (Ian 2026-12-02: "make more videos ... automate
    # the pi"). motion_post turns the photo into ~4 s of real motion (free Hugging Face
    # Wan 2.2) inside a designed layout with music. Odd days already go to carousels.
    # Any failure (ZeroGPU quota, Space down) falls through to the still post below.
    media, fmt_name = "IMAGE", "editorial"
    # Off since 2026-12-22: Instagram gets two product reels a day from the daily poster, and
    # the free video quota (about 2 clips a day) goes to those.
    if False:
        try:
            import motion_post
            mp4 = SOCIAL / "instagram" / f"ig-motion-{datetime.now():%Y-%m-%d}-{asin}.mp4"
            if motion_post.make(photo, mp4, headline, subline, key=asin, kicker=studio.kicker_for(asin)):
                out, media, fmt_name = mp4, "REELS", "motion"
        except Exception as e:  # noqa: BLE001
            print(f"  [ig] motion post failed, posting the still: {str(e)[:160]}")
    if media == "IMAGE":
        # rotating look (2026-12-02); the IG grid should not repeat the pin's layout either
        look = studio.render_varied("ig", photo, png, headline, subline, fmt="ig",
                                    kicker=studio.kicker_for(asin), key=asin,
                                    options=_still_looks(name), check=_finished_ok)
        if not look:
            return False
        Image.open(png).convert("RGB").save(out, "JPEG", quality=94, optimize=True)  # IG API: JPEG only
        png.unlink(missing_ok=True)
    caption = (f"{headline}\n\n{scrub_prices(desc)[:600]}\n\nSave this for later.\n\n"
               "🔗 This product: tap the link in our bio → 'From our videos' at the top.\n\n"
               "As an Amazon Associate we earn from qualifying purchases.\n\n"
               "#amazonfinds #homefinds #amazonhome #trendingnow #homeinspo")
    qp = SOCIAL / "post_queue.json"
    q = json.loads(qp.read_text())          # re-read right before writing (06:20 job writes it too)
    lst = q if isinstance(q, list) else q.setdefault("queue", [])
    lst.insert(0, {"id": f"ig-{fmt_name}-{datetime.now():%Y-%m-%d}-{asin}", "name": scrub_prices(title)[:60],
                   "media_type": media, "image_url": f"{SITE}/{out.relative_to(ROOT)}",
                   "caption": caption[:2100], "status": "ready", "source": "editorial",
                   "format": fmt_name, "asin": asin,
                   "queued_at": datetime.now(timezone.utc).isoformat()})
    qp.write_text(json.dumps(q, indent=2))
    led_p = SOCIAL / "ig_format_posts.json"
    led = json.loads(led_p.read_text()) if led_p.exists() else []
    led.append({"date": datetime.now().strftime("%Y-%m-%d"), "hook": headline, "asin": asin,
                "name": _strip_brand(_short_name(name, limit=70)), "format": fmt_name})
    led_p.write_text(json.dumps(led[-60:], indent=1))
    print(f"  [ig] {fmt_name} post queued first on Instagram: {out.name}")
    return True


def already_queued(asin: str, queue: list[dict]) -> bool:
    # allow_repin: retired only for its old design (2026-10-20), not for the product.
    return any(p.get("asin") == asin and not p.get("allow_repin") for p in queue)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=10, help="max new pins this run")
    ap.add_argument("--force", action="store_true", help="re-pin even if queued")
    args = ap.parse_args()

    global DROPS
    DROPS = price_drops_map()
    reg = load_json(REGISTRY_PATH, {})
    entries = registry_entries(reg)
    # Priority for the back-to-college sprint (Associates deadline ~2026-09-17):
    #   1. verified price drops  — highest intent, and data only we have
    #   2. dorm/college products — mid-August is peak move-in and it is the one moment
    #      our category, real search demand and buying season line up
    #   3. everything else
    # Without this the generator just walks the registry in insertion order, so the dorm
    # products (newest, therefore last) never got pinned at all.
    # Exploit what converts, but never stop exploring.
    #
    # Evidence says bathroom/bedroom textiles sell (the 14 orders on Aug 24 came from
    # them). But a hardcoded winner list ossifies: today's untuned run pinned a
    # hummingbird feeder, and an over-tuned one would pin nothing but shower curtains
    # until the season turns. Themes therefore live in social/proven_themes.json as
    # DATA - a new winner can be promoted without a deploy - and a fixed share of every
    # batch is reserved for products in no proven theme at all, newest first.
    #
    # Exploiting a known winner compounds; only exploring finds the next one.
    themes = load_json(SOCIAL / "proven_themes.json", {}) or {}
    PROVEN_WORDS = tuple(
        w for t in (themes.get("themes") or []) for w in (t.get("words") or []))
    EXPLORE_RATIO = float(themes.get("explore_ratio") or 0.35)

    def _is_proven(e):
        blob = (str(e.get("product_name", "")) + " " +
                " ".join(e.get("categories") or [])).lower()
        return any(w in blob for w in PROVEN_WORDS)

    def _freshness(e):
        """Newest-discovered first, so exploration tests genuinely new products."""
        return str(e.get("added_at") or e.get("price_verified_at") or "")

    def _theme_of(e):
        """Which proven theme an entry belongs to, or "" — used to keep a day's pins
        coherent as a SET.

        The single most valuable thing in our data: Aug 24 was 6 clicks that produced
        14 ITEMS. One household bought a whole shower setup (curtain, liner, hooks,
        rod) plus mattress protectors and sheets in one session. A buyer furnishing a
        room buys the room, not one item — so pins that arrive as a coherent set are
        worth far more per visitor than six unrelated products.
        """
        blob = (str(e.get("product_name", "")) + " " +
                " ".join(e.get("categories") or [])).lower()
        for t in (themes.get("themes") or []):
            if any(w in blob for w in (t.get("words") or [])):
                return t.get("name", "")
        return ""

    drops   = [e for e in entries if e.get("asin") in DROPS]
    proven  = [e for e in entries if e.get("asin") not in DROPS and _is_proven(e)]
    # Cluster the proven lane by room so consecutive pins build a set.
    proven.sort(key=_theme_of)
    explore = [e for e in entries if e.get("asin") not in DROPS and not _is_proven(e)]
    # IN-SEASON leads the explore lane. Hardcoding "dorm" here was right in August and
    # actively wrong by 2 September: Pinterest is a search engine, dorm searches collapse
    # after mid-August, and we were still spending every pin slot on them. Seasonality now
    # comes from social/seasonal_themes.json, keyed by month, so it stays correct without
    # a deploy — and themes past their window are dropped from the priority lane rather
    # than quietly consuming slots.
    seasonal = load_json(SOCIAL / "seasonal_themes.json", {}) or {}
    month = str(datetime.now(timezone.utc).month)
    in_season = [t.lower() for t in (seasonal.get("months", {}).get(month) or [])]
    retired = {k.lower(): v for k, v in (seasonal.get("retired_after") or {}).items()}

    def _seasonal_rank(e):
        blob = (str(e.get("product_name", "")) + " " +
                " ".join(e.get("categories") or [])).lower()
        for term in retired:
            if term in blob and int(month) > int(retired[term]):
                return -1          # out of season — actively demote
        return 1 if any(t in blob for t in in_season) else 0

    # Drop off-niche products entirely rather than ranking them low. A Bluey water
    # bottle, a bento box or a TV wall mount should never occupy a pin slot on a
    # home-organization account at any priority — they drifted into the vetted pool via
    # best-seller harvesting and were consuming slots on 2026-09-02.
    off_niche = [w.lower() for w in (seasonal.get("off_niche_block") or [])]

    def _off_niche(e):
        blob = (str(e.get("product_name", "")) + " " +
                " ".join(e.get("categories") or [])).lower()
        return any(w in blob for w in off_niche)

    if off_niche:
        before = len(explore)
        explore = [e for e in explore if not _off_niche(e)]
        proven = [e for e in proven if not _off_niche(e)]
        if before != len(explore):
            print(f"  [niche] dropped {before - len(explore)} off-niche from explore lane")

    explore.sort(key=lambda e: (_seasonal_rank(e), _freshness(e)), reverse=True)
    print(f"  [season] month {month} themes: {', '.join(in_season) or '(none set)'}")

    # Interleave so a short run still gets both lanes, not all-proven then all-explore.
    every = max(2, round(1 / EXPLORE_RATIO)) if EXPLORE_RATIO > 0 else 10**9
    entries, pi, xi = list(drops), 0, 0
    while pi < len(proven) or xi < len(explore):
        if (len(entries) - len(drops) + 1) % every == 0 and xi < len(explore):
            entries.append(explore[xi]); xi += 1
        elif pi < len(proven):
            entries.append(proven[pi]); pi += 1
        elif xi < len(explore):
            entries.append(explore[xi]); xi += 1
    print(f"  [mix] {len(drops)} price-drop, {len(proven)} proven-theme, "
          f"{len(explore)} exploratory (1 in {every} pins explores)")

    # TRENDING NOW goes first: anything on Amazon's best-seller charts in the last 3 days.
    # Ian, 2026-10-06: "make sure you are putting out trending products". Only 4 of 32 pins
    # posted 9/29-10/6 were on a current chart; the lanes above rank drops and old proven
    # themes ahead of what is selling today.
    trend_now = set()
    for f in sorted((SOCIAL).glob("trending_picks_*.json"))[-3:]:
        d = load_json(f, {})
        trend_now |= {p.get("asin") for p in (d if isinstance(d, list) else d.get("picks", []))}
    # ...plus every proven product on today's all-category scan (chart_scan.py).
    chart_rank = {it["asin"]: i for i, it in enumerate(chart_now())}
    trend_now |= set(chart_rank)
    hot = [e for e in entries if e.get("asin") in trend_now]
    # Most likely to earn first (product_value.py, 2026-12-22; it was chart rank alone).
    import product_value
    _ch = {it["asin"]: it for it in chart_now()}
    _m = lambda e: dict(e, **_ch.get(e.get("asin"), {}))
    hot.sort(key=lambda e: -product_value.value(_m(e)) * product_value.draws_well(_m(e)))
    entries = hot + [e for e in entries if e.get("asin") not in trend_now]
    print(f"  [trending] {len(hot)} products on this week's charts lead the run")
    if not entries:
        print("ERROR: no registry entries", file=sys.stderr)
        return 1

    PINS_DIR.mkdir(parents=True, exist_ok=True)
    queue = load_json(QUEUE_PATH, [])
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    made = 0
    tried = 0
    ig_done = False   # one editorial Instagram post per run (queue_ig_editorial)

    # Gift lane: in season, 1 in every N slots goes to a gift pin, best-reviewed first,
    # each product at most one gift pin ever.
    n_gift = gift_share(datetime.now(timezone.utc))
    if n_gift:
        gifted = {p.get("asin") for p in queue if p.get("board") == GIFT_BOARD[0]}
        gifts = [dict(e, _gift=True) for e in entries
                 if gift_eligible(e) and e.get("asin") not in gifted]
        # Keyword matching let a towel ring, stick-on hooks and a desk file organizer
        # onto the gift board. Only products people actually GIVE stay (score >= 7).
        scores = giftability(gifts)
        gifts = [g for g in gifts if scores.get(g.get("asin"), 0) >= 7]
        # Gift ideas that are ALSO on this week's best-seller charts first, then by reviews.
        gifts.sort(key=lambda e: (e.get("asin") in trend_now,
                                  int(re.sub(r"\D", "", str(e.get("verified_reviews"))) or 0)),
                   reverse=True)
        # Two listings named "Queen Size 4 Piece Sheet Set" are one gift idea, not two.
        seen_names, uniq = {p.get("gift_key") for p in queue if p.get("gift_key")}, []
        for e in gifts:
            key = str(e.get("product_name", "")).lower()[:40]
            if key not in seen_names:
                seen_names.add(key); uniq.append(e)
        gifts = uniq
        mixed, gi = [], 0
        for e in entries:
            if gi < len(gifts) and len(mixed) % n_gift == 0:
                mixed.append(gifts[gi]); gi += 1
            mixed.append(e)
        entries = mixed
        print(f"  [gift] {len(gifts)} gift-eligible; 1 in {n_gift} slots is a gift pin")

    # 12/31: four of a day's four new pins were curtains. One of each kind may wait in the queue.
    waiting = {product_kind(str(p.get("title"))) for p in queue if not p.get("posted_at") and not p.get("blocked")
               and str(p.get("queued_at", ""))[:10] >= (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%d")}
    # 2027-01-01: that only looked at pins still waiting, so curtains went out every single day.
    waiting |= {product_kind(str(p.get("title"))) for p in queue if str(p.get("posted_at") or "")[:10]
                > (datetime.now(timezone.utc) - timedelta(days=KIND_REST_DAYS)).strftime("%Y-%m-%d")}
    waiting -= {""}
    print(f"  [variety] resting types: {', '.join(sorted(waiting)) or 'none'}")
    for entry in entries:
        if made >= args.max:
            break
        asin = entry["asin"]
        if not args.force and product_kind(str(entry.get("product_name") or "")) in waiting:
            continue
        # Hard gate: only ASIN-verified products may become pins (April 2026
        # dead-ASIN incident). status="live" is set by the verification flow.
        if entry.get("status") != "live":
            print(f"  [skip] {asin} status={entry.get('status')!r} — not ASIN-verified")
            continue
        # A verified price drop is NEW information about a product we may already have
        # pinned at the old price, so it earns a fresh pin. Without this, the two most
        # compelling drops we had were silently skipped for being "already queued".
        why = _blocked_product(entry.get("product_name") or "")
        if why:
            print(f"  [skip] {asin} {why} — {(entry.get('product_name') or '')[:44]}")
            continue
        drop = DROPS.get(asin)
        gift = bool(entry.get("_gift"))
        if gift and any(p.get("asin") == asin and p.get("board") == GIFT_BOARD[0]
                        for p in queue):
            continue          # one gift pin per product
        # A product back on the charts earns a FRESH pin if its last one is 30+ days old:
        # Pinterest treats a new image as new content, and it is selling again now.
        last = max((p.get("queued_at", "") for p in queue if p.get("asin") == asin), default="")
        recharted = asin in trend_now and last and last[:10] < (
            datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")
        if not args.force and already_queued(asin, queue) and not drop and not gift \
                and not recharted:
            continue
        if drop and any(p.get("asin") == asin
                        and p.get("drop_observed_to") == drop.get("observed_to")
                        for p in queue):
            continue          # already pinned THIS drop; don't repeat it
        board, board_q = GIFT_BOARD if gift else board_for(entry)
        # Photo first, words second (2026-12-22): most products that fail, fail here, and the
        # copy took a minute or more each. The product or nothing: the stock-photo and AI-room
        # fallbacks put a tea tray under "Light Up Backyard Game Night".
        bg_path = PINS_DIR / f"bg-{date_str}-{asin}{'-gift' if gift else ''}.jpg"
        from reel_producer import cf_left
        # Known to come out wrong, or nothing to compare with: skip without counting it as a try.
        if photo_blocked(asin) or not _listing_photo_url(asin):
            continue
        # Today's chart price beats the registry's old one (hangers: "under $30", really $21.59).
        if _ch.get(asin, {}).get("price"):
            entry = dict(entry, verified_price=_ch[asin]["price"])
        if cf_left() < 320:      # two tries at 1024x1280; the share itself is CF_SHARE
            print(f"  [pin] this job's image share is used up ({cf_left()} left), stopping")
            break
        ok_photo, _note = product_pin_ai(str(entry.get("product_name") or ""), board, bg_path,
                                         asin=asin, allow_dev=False)
        print(f"  [ai-product] {asin}: {'OK' if ok_photo else 'reject'} — {_note}")
        if not ok_photo or "no listing photo" in _note:
            tried += 1
            if tried >= 12:      # ~2 renders each; leaves free quota for the reels and grids
                print("  [pin] 12 photos rejected today, stopping")
                break
            continue
        copy = claude_copy(entry, board)
        if not copy:   # say so: a silent template fallback shipped brand-name pins 2026-10-20
            print(f"  [copy] {asin} Claude copy unavailable — template copy")
            copy = template_copy(entry, board)
        # Do not WRITE an angle that is out of season. The product is usually fine —
        # floating shelves, laundry hampers and storage carts sell all year — but
        # "Floating Shelves for Bedside & Dorm Room" is aimed at a search that
        # collapsed in mid-August, and we were still authoring it in September.
        # The fabrication gate guarded reels, carousels and the copy library but was
        # never wired into PINS — the one surface that has actually produced a sale.
        # A live description read "the bathroom storage upgrade I wish I would have
        # found sooner". Nobody here used it. Fifth instance of one rule enforced at
        # some stages and not others.
        _fake = fabrication_match(
            f"{copy.get('title','')} {copy.get('description','')}")
        if _fake:
            alt = template_copy(entry, board)
            if fabrication_match(f"{alt.get('title','')} {alt.get('description','')}"):
                print(f"  [skip] {asin} fabricated experience ({_fake!r}) in both "
                      f"Claude and template copy")
                continue
            print(f"  [copy] {asin} rewrote fabricated experience ({_fake!r})")
            copy = alt
        _pt = _POINTS_AT_PHOTO.search(" ".join(str(copy.get(k, "")) for k in
                                               ("title", "description", "overlay_hook")))
        if _pt:
            alt = template_copy(entry, board)
            if _POINTS_AT_PHOTO.search(f"{alt.get('title','')} {alt.get('description','')}"):
                print(f"  [skip] {asin} copy points at the photo ({_pt.group()!r})")
                continue
            print(f"  [copy] {asin} rewrote copy pointing at the photo ({_pt.group()!r})")
            copy = alt

        _stale = dead_season_hit(
            f"{copy.get('title','')} {copy.get('description','')}")
        if _stale:
            alt = template_copy(entry, board)
            if dead_season_hit(f"{alt.get('title','')} {alt.get('description','')}"):
                print(f"  [skip] {asin} out-of-season angle ({_stale!r}) and the "
                      f"template repeats it — leaving it for its season")
                continue
            print(f"  [copy] {asin} rewrote an out-of-season angle ({_stale!r})")
            copy = alt
        name = entry.get("product_name", "")
        # A headline must say what the pin is about. "A Gift They'll Actually Use" ran on 3
        # of 8 pins (2026-10-14..16) — the board fallback hooks are generic by design.
        # Replace any generic or recently used headline with the search phrase + the item.
        hook = (copy.get("overlay_hook") or "").strip()
        recent_hooks = {str(p.get("overlay_hook", "")).lower() for p in queue[-60:]}
        if not hook or hook in _BOARD_HOOK.values() or hook.lower() in recent_hooks:
            try:
                from video_pin import item_headline
                hook = item_headline(name, _search_phrase(board, name)) or ""
            except Exception:
                hook = ""
            if not hook:   # never a cut-off product name ("Clear 50lb(Max)...")
                from video_pin import clean_headline
                hook = clean_headline(_strip_brand(_short_name(name, limit=80)), limit=44)
            copy["overlay_hook"] = hook
        pexels_q = (copy.get("pexels_query") or "").strip()
        # Prefer a query built from the product itself; only keep Claude's if it actually
        # relates to the product.
        if not pexels_q or not _photo_matches_product(pexels_q, name):
            pexels_q = _product_photo_query(name, board_q)

        bg_ok = ai_bg = ai_product = True      # judged above

        price = entry.get("verified_price", "")
        img_path = PINS_DIR / f"pin-{date_str}-{asin}{'-gift' if gift else ''}.png"
        # Brand A/B test (Ian, 2026-10-17): each pin is randomly Direction A "Measured" or
        # Direction B "Golden Hour" by its id, so both arms get the same days, boards and
        # products. The winner is picked by money; see brand_ab.py / BRAND_REFRESH.md.
        import brand_ab
        variant = brand_ab.variant_for(img_path.stem)
        headline = scrub_prices(copy.get("overlay_hook") or _short_name(entry.get("product_name", "")))
        _hw = {w for w in re.findall(r"[a-z0-9]+", headline.lower()) if len(w) > 2}
        _nw = set(re.findall(r"[a-z0-9]+", name.lower()))
        name_like = bool(_hw) and len(_hw & _nw) / len(_hw) >= 0.7   # "LiBa Shower Curtain PEVA 8G"
        if (not copy.get("overlay_hook") or re.search(r"ideas:\s*\w+$", headline, re.I)
                or len(headline.split()) < 3 or "$" in headline or name_like):
            # No hook = template copy, and the fallback is the product name with its brand.
            # The search-phrase fallback reads as a label ("Home Organization Ideas: Basket").
            try:
                from _claude_api import call_claude
                h = call_claude(
                    "Write ONE Pinterest pin headline, 3-7 words, for this product: "
                    f"{name}. Shape: the small problem it fixes, or what fits where "
                    "(e.g. 'Laundry that stops spilling over', 'Bins that fit a 12 in cube "
                    "shelf'). No price, no brand, no hype words, no first-person claims. "
                    "Reply with the headline only.", max_turns=1, timeout=90).strip().strip('"')
                if 2 < len(h.split()) <= 9 and not fabrication_match(h) and "$" not in h:
                    headline = h
            except Exception as e:  # noqa: BLE001
                print(f"  [headline] fallback kept ({e})")
        if _POINTS_AT_PHOTO.search(headline):
            from video_pin import clean_headline
            headline = clean_headline(_strip_brand(_short_name(name, limit=80)), limit=44)
        # Does the line make sense for THIS product? "Lost Signal that still won't leak" (12/22)
        # read a colour name as a feature; "Fresh scent that fills any room" promised a result.
        v = re.search(r"\{.*\}", _claude_text(
            f"Amazon listing title: {name}\nPin headline: {headline}\nFix the headline if needed. It "
            "must make sense to a shopper who has not seen the listing, name or clearly imply the "
            "kind of product, claim nothing the title does not state, and never use a colour, "
            "pattern or model name (e.g. 'Lost Signal') as if it were a feature. 3-8 words, no "
            'price, no brand. Reply ONLY JSON: {"ok": true/false, "headline": "<same or fixed>"}'), re.S)
        try:
            fixed = str(json.loads(v.group())["headline"]).strip() if v else ""
        except (ValueError, KeyError):
            fixed = ""
        if 2 < len(fixed.split()) <= 9 and fixed != headline and not fabrication_match(fixed):
            print(f"  [headline] {headline!r} -> {fixed!r}")
            headline = fixed
        kicker = _search_phrase(board) or "Golden Home picks"
        words = shopper_words(name, price_band(price)) if ai_product and not gift else None
        if words:
            kicker, headline = words["kicker"], words["headline"]
            copy = {**copy, "title": words["title"], "description": words["description"], "overlay_hook": headline}
            print(f"  [words] {kicker} | {headline} | {words['title']}")
        if "$" in headline:   # bands live in the chip, never an exact-ish "$8" headline
            headline = re.sub(r"\s*(under|for|just|only)?\s*\$\d[\d.,]*", "", headline, flags=re.I).strip(" -—,:")
        band = price_band(price)
        tape = brand_ab.tape_text(name)   # listing title only, never read off the photo
        photo = bg_path if bg_ok else None
        # Both arms carry IDENTICAL words (marketing dept, 2026-10-19): kicker, headline,
        # one detail (size from the title, else the rating) and the price band.
        detail = tape     # never the star rating (Amazon Program Policies 2(t))
        layout = "brand_ab"
        if ai_product:
            # Canva-style editorial layout (Ian 2026-11-30: "The canva content is high
            # quality. That is how all of our content should be"). The photo shows the
            # product, so the panel says why it is worth a look: its chart status.
            cats = {str(c).lower() for c in entry.get("categories") or []}
            status = ("New on Amazon" if "new home" in cats else
                      "Trending on Amazon" if "movers" in cats else
                      "Amazon Best-Seller" if entry.get("added_at") == "chart" else detail)
            # 2026-12-02 (Ian: "mix it up, give variety"): rotate through five designed
            # looks (editorial, arch, magazine, poster, product cut-out spotlight) so a
            # board never shows the same layout twice in a row. studio.py falls through to
            # the next look if one fails; editorial is in the rotation and is the fallback.
            import studio
            editorial_sub = (" · ".join(x for x in (status, band) if x) if SHOW_PRICES else
                             " · ".join(x for x in (detail, band or "See today's price on Amazon") if x))
            used = studio.render_varied("pin", photo, img_path, headline, editorial_sub, fmt="pin",
                                        kicker=kicker, key=asin,
                                        options=_still_looks(name), check=_finished_ok)
            if used:
                layout = used
        if layout != "brand_ab":
            pass
        elif variant == "A":
            brand_ab.a_product(headline, kicker, photo,
                               detail or band.lower(), band, img_path)
        else:
            brand_ab.b_product(headline, photo, " · ".join(x for x in (detail, band.lower()) if x),
                               img_path, kicker=kicker)

        # Gift pins go out as VIDEO pins when a clean real-footage clip can be found
        # (automation/video_pin.py: Pexels HD, no faces, subject is the main focus).
        # The still above stays as the fallback. Videos are built and posted on the Pi,
        # so they live in an untracked folder — social/pinterest is already ~360 MB in
        # git and GitHub Pages has a 1 GB cap.
        video_rel = None
        if gift:
            try:
                from video_pin import make_video_pin, queries_for
                subject = _strip_brand(_short_name(name, limit=60))
                vq = [q for q in dict.fromkeys(
                    queries_for(name) + [f"{_product_photo_query(name, board_q)} close up", pexels_q]) if q]
                mp4 = PINS_DIR / "video" / f"pin-{date_str}-{asin}-gift.mp4"
                if make_video_pin(vq, subject,
                                  copy.get("overlay_hook") or _short_name(name),
                                  _short_name(name), price, _search_phrase(board), mp4):
                    video_rel = str(mp4.relative_to(ROOT))
            except Exception as e:  # noqa: BLE001 — a video must never cost the still pin
                print(f"  [video] {asin} failed ({e}); posting the still")

        # Direct-to-Amazon by default, hub for roughly one pin in four.
        #
        # Evidence, 2026-08-30: Pinterest is the only channel that has produced sales.
        # Pins on Aug 20-22 pointed at hub pages; Aug 23-25 pointed straight at
        # products, and the 14 orders landed on Aug 24. With Amazon's 24-hour cookie
        # those orders came from the DIRECT pins. Routing through a hub adds a hop
        # between a ready buyer and the buy button, and every hop loses people.
        #
        # Keeping one in four on hubs preserves on-site traffic (hubs carry their own
        # /dp/ links and feed SEO), without putting a detour in front of the majority.
        hub = blog_url_for(entry)
        # Half of product pins go to our own page (2026-10-24): an account whose pins are
        # nearly all direct amazon.com affiliate links reads as low-trust to Pinterest, and
        # distribution fell to ~0 from Oct 9. Gift shoppers still go straight to the product.
        use_hub = hub and (len(queue) % 2 == 1) and not gift
        link = f"{hub}?v={variant}" if use_hub else build_affiliate_url(asin, "pinterest", subtag=f"brand{variant}",
                                                                     tag=BRAND_TAGS[variant])
        rel = str(img_path.relative_to(ROOT))
        queue.append({
            "id": f"pin-{date_str}-{asin}" + ("-gift" if gift else ""),
            "asin": asin,
            "board": board,
            "title": _last_minute_title(scrub_prices(_drop_title(copy["title"], DROPS.get(asin))), gift)[:100],
            "description": (strip_ratings(scrub_prices(_drop_desc(copy["description"], DROPS.get(asin))))[:430]
                            + (" Order by mid-December for the best chance of Christmas delivery."
                               if datetime.now().month == 12 and datetime.now().day <= 18 else "")),
            "link": link,
            "image_path": video_rel or rel,
            "media": "video" if video_rel else "image",
            "fallback_image_path": rel if video_rel else None,
            "image_url": f"{RAW_GH_BASE}/{rel}",
            "queued_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "posted": False,
            "source": "pinterest_pipeline",
            "drop_observed_to": (DROPS.get(asin) or {}).get("observed_to"),
            "gift_key": str(entry.get("product_name", "")).lower()[:40] if gift else None,
            "overlay_hook": copy.get("overlay_hook", ""),
            "recharted": bool(recharted),
            "variant": variant,              # brand A/B arm (2026-10-18)
            "layout": layout,                # "editorial" = Canva-style HTML pin (2026-11-30)
            "ai_image": ai_bg and not video_rel,   # internal tracking only. Ian 2026-10-19: no
            # self-label unless a platform or law requires it; never strip/evade detection.
        })
        made += 1
        waiting |= {product_kind(name)} - {""}      # and not twice in this run
        print(f"  [pin] {asin} board={board!r} link={'blog' if link.startswith(SITE) else 'amazon'} -> {rel}")
        if ai_product and not ig_done:    # any product-photo layout, not only "editorial"
            ig_done = queue_ig_editorial(photo, headline, editorial_sub, asin, name,
                                         copy["title"], copy["description"])

    # Re-read and MERGE before writing. This run holds an in-memory copy taken at
    # startup and generation takes ~15 minutes (10 pins, each with image work), so any
    # other writer in that window gets clobbered by a blind write. That is exactly what
    # happened to the collage pins: the 06:20 collage job appended its entry at
    # 10:21 UTC while this job, started 10:10, was still queuing pins at 10:25 — and
    # then overwrote it. Two collages were generated on 2026-09-11/12 and neither ever
    # reached the queue, so the format Pinterest saves ~2x more often never published.
    on_disk = []
    if QUEUE_PATH.exists():
        try:
            on_disk = json.loads(QUEUE_PATH.read_text())
            if isinstance(on_disk, dict):
                on_disk = on_disk.get("queue", [])
        except (json.JSONDecodeError, OSError) as e:
            print(f"[pinterest] could not re-read queue to merge ({e}); writing ours")
            on_disk = []
    ours = {e.get("id") for e in queue if isinstance(e, dict)}
    added_elsewhere = [e for e in on_disk
                       if isinstance(e, dict) and e.get("id") not in ours]
    if added_elsewhere:
        queue.extend(added_elsewhere)
        print(f"[pinterest] merged {len(added_elsewhere)} entry(s) another job added "
              f"while we were generating: "
              f"{[e.get('id') for e in added_elsewhere][:4]}")

    QUEUE_PATH.write_text(json.dumps(queue, indent=2))
    print(f"[pinterest] generated {made} new pin(s); queue now {len(queue)} total -> {QUEUE_PATH.relative_to(ROOT)}")

    # Commit+push the queue right away: the 06:30 ghp-daily-loop and the
    # ~10:13 ghp-daily-strategy jobs `git reset --hard origin/main`, which
    # silently deleted freshly generated (uncommitted) queue entries.
    if made:
        import subprocess
        def _git(*a):
            return subprocess.run(["git", "-C", str(ROOT), *a],
                                  capture_output=True, text=True, timeout=120)
        try:
            _git("add", str(QUEUE_PATH))
            c = _git("commit", "-m", f"pinterest: queue +{made} pin(s) [generator]")
            if c.returncode == 0:
                _git("pull", "--rebase", "--autostash", "--quiet", "origin", "main")
                p = _git("push", "--quiet", "origin", "main")
                if p.returncode != 0:
                    print(f"[pinterest] queue push failed: {p.stderr.strip()[:200]}")
        except Exception as e:
            print(f"[pinterest] queue git sync error (non-fatal): {e}")

    if made:
        append_log_entry(
            agent="Pinterest Pipeline",
            ran=f"Generated {made} pin(s) for the Pinterest traffic engine",
            changed=str(QUEUE_PATH.relative_to(ROOT)),
            external="Pexels (backgrounds) + Claude CLI (pin copy)",
            hint="post_pinterest.py (Pi) drains pinterest_queue.json once a Pinterest business account is logged into the Pi Chromium profile.",
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())

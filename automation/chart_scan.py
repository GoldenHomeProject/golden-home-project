#!/usr/bin/env python3
"""chart_scan.py — every morning, what is ACTUALLY selling in our categories right now.

Ian, 2026-10-20: "make sure you are posting high quality trending products, or great
products people would use and need". The only trend feed was trending_daily.py: ONE
category a day, 6 picks, and it deliberately skips anything featured before (right for a
blog page, wrong for pins, because it drops the steadiest best-sellers). On 10/20 only 4
of 36 pending pins were on a current chart.

This reads every category chart trending_daily knows plus Amazon's Home & Kitchen
Movers & Shakers (biggest sales-rank gains in 24h, i.e. what is taking off), keeps only
proven products ($5-35, 4.5+ stars, 5k+ reviews, genuinely in-category, no consumables
or health/beauty) and writes social/chart_now.json for the pin generator. 11 page loads
a day from the Pi's home connection, a few seconds apart.

Run (Pi):  xvfb-run -a ~/.ghp-trending/venv/bin/python automation/chart_scan.py
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "automation"))

from category_identity import in_category, off_niche_hit  # noqa: E402
from trending_daily import CATEGORY_ROTATION, qualify, scrape_bestsellers  # noqa: E402

OUT = ROOT / "social" / "chart_now.json"
SEEN = ROOT / "social" / "chart_seen.json"
MOVERS = ("Movers", "home", "https://www.amazon.com/gp/movers-and-shakers/home-garden/")
# 2026-11-30 (Ian: "find cool, trending, highly desired and selling products"): the
# whole-store charts, not just our sub-categories. The top of Home & Kitchen is HydroJug,
# Stanley, Owala, Echo, Ninja, Dyson, heated throws: none of it was ever pinned because
# only the textile and organisation sub-charts were read. Not category-checked, like
# Movers: being on the top chart IS the reason to pin it.
WHOLE_STORE = [
    ("Top Home", "home", "https://www.amazon.com/gp/bestsellers/home-garden/"),
    ("Top Kitchen", "kitchen", "https://www.amazon.com/gp/bestsellers/kitchen/"),
    ("New Home", "home", "https://www.amazon.com/gp/new-releases/home-garden/"),
]
# 2026-12-09 (Ian: "GHP should promote anything that is selling to make money",
# "I've told you multiple times to find any trending products"): every big Amazon
# department's best-seller chart, not just Home & Kitchen. Labels start with "Top "
# so downstream code treats them as whole-store trend charts (pinterest_pipeline
# board_for, evening_auto copy "Amazon's <dept> best-seller list").
# Reading all 9 on top of the ~13 home charts in one run got about half the pages back
# EMPTY (Amazon slows a burst of loads), so DEPT_PER_DAY rotate daily and each
# department's products are carried for CARRY_DAYS: every department stays in the feed.
DEPT_PER_DAY = 3
CARRY_DAYS = 3
DEPARTMENTS = [
    ("Top Electronics", "all", "https://www.amazon.com/gp/bestsellers/electronics/"),
    ("Top Toys", "all", "https://www.amazon.com/gp/bestsellers/toys-and-games/"),
    ("Top Beauty", "all", "https://www.amazon.com/gp/bestsellers/beauty/"),
    ("Top Fashion", "all", "https://www.amazon.com/gp/bestsellers/fashion/"),
    ("Top Sports", "all", "https://www.amazon.com/gp/bestsellers/sporting-goods/"),
    ("Top Pet Supplies", "all", "https://www.amazon.com/gp/bestsellers/pet-supplies/"),
    ("Top Tools", "all", "https://www.amazon.com/gp/bestsellers/hi/"),
    ("Top Baby", "all", "https://www.amazon.com/gp/bestsellers/baby-products/"),
    ("Top Video Games", "all", "https://www.amazon.com/gp/bestsellers/videogames/"),
]
UNCHECKED = {"Movers"} | {n for n, _, _ in WHOLE_STORE + DEPARTMENTS}
# Commodities that slip past trending_daily's 60-char head check ("13 Gallon Flextra
# Strength Tall Kitchen Drawstring..." is trash bags): pennies of commission, no pin appeal.
# Service plans ("Blink Plus Plan with monthly auto-renewal", #1 on Tools 2026-12-09) are
# not a product anyone can be shown.
LOW_VALUE = re.compile(r"\b(trash|garbage|drawstring bags?|gallon .*bags?|"
                       r"plan with|subscription|auto-renewal|gift cards?|egift)\b", re.I)


def todays_departments(today) -> list:
    k = today.toordinal() * DEPT_PER_DAY
    return [DEPARTMENTS[(k + i) % len(DEPARTMENTS)] for i in range(DEPT_PER_DAY)]


def carried(scraped_labels: set, today) -> list:
    """Yesterday's products for every chart that returned nothing today (not scanned in
    this rotation, or an empty page), if seen within CARRY_DAYS."""
    try:
        old = json.loads(OUT.read_text())
    except (OSError, ValueError):
        return []
    base = (old.get("captured_at") or "")[:10]
    out = []
    for i in old.get("items", []):
        seen = i.get("seen") or base
        try:
            age = (today - datetime.fromisoformat(seen).date()).days
        except ValueError:
            continue
        if i.get("category") not in scraped_labels and age <= CARRY_DAYS:
            out.append({**i, "seen": seen})
    return out


def main() -> int:
    today = datetime.now(timezone.utc).date()
    depts = todays_departments(today)
    print("[chart-scan] departments today:", ", ".join(n for n, _, _ in depts))
    nodes = WHOLE_STORE + depts + list(CATEGORY_ROTATION) + [MOVERS]
    items = scrape_bestsellers(nodes)
    keep = []
    for it in qualify(items):
        title, cat = it.get("title") or "", it.get("cat_label") or ""
        if off_niche_hit(title) or LOW_VALUE.search(title):
            continue
        if cat not in UNCHECKED and not in_category(title, cat):
            continue
        keep.append({
            "asin": it["asin"], "name": title, "price": it.get("price"),
            "rating": it.get("rating"), "reviews": it.get("reviews"), "rank": it.get("rank"),
            "category": cat, "source": "movers" if cat == "Movers" else ("top" if cat in UNCHECKED else "bestsellers"),
            "seen": today.isoformat(), "img": it.get("img"),
        })
    if len(keep) < 5:   # a blocked or broken scrape must not wipe yesterday's good feed
        print(f"[chart-scan] only {len(keep)} qualified of {len(items)} scraped — keeping old file")
        return 1
    got = {i.get("cat_label") for i in items}
    have = {k["asin"] for k in keep}
    carry = [c for c in carried(got, today) if c["asin"] not in have]
    print(f"[chart-scan] carried {len(carry)} products from charts not read today")
    keep += carry
    now = datetime.now(timezone.utc)
    OUT.write_text(json.dumps({"captured_at": now.isoformat(timespec="seconds"),
                               "items": keep}, indent=1))
    # Last day each product was on a chart, for trend_gate (posts are made a day or two ahead).
    try:
        seen = json.loads(SEEN.read_text())
    except (OSError, ValueError):
        seen = {}
    for k in keep:
        seen[k["asin"]] = max(str(k.get("seen") or ""), seen.get(k["asin"], ""))
    old = (today - timedelta(days=14)).isoformat()
    SEEN.write_text(json.dumps({a: d for a, d in sorted(seen.items()) if d >= old}, indent=0))
    by = {}
    for k in keep:
        by[k["category"]] = by.get(k["category"], 0) + 1
    print(f"[chart-scan] {len(keep)} proven chart products of {len(items)} scraped: {by}")

    def _git(*a):
        return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True)
    _git("add", str(OUT), str(SEEN))
    if _git("diff", "--staged", "--quiet").returncode:
        _git("-c", "user.name=GHP Ops", "-c", "user.email=goldenhomeprojectllc@gmail.com",
             "commit", "-q", "-m", f"charts: {len(keep)} proven chart products {now:%Y-%m-%d}")
        _git("-c", "rebase.autoStash=true", "pull", "--rebase", "-q", "origin", "main")
        r = _git("push", "-q", "origin", "main")
        print("[chart-scan] pushed" if r.returncode == 0 else f"[chart-scan] push failed {r.stderr[:150]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

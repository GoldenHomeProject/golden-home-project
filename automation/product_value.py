#!/usr/bin/env python3
"""product_value.py: which of today's selling products to promote first.

Ian, 2026-12-22: "make all the reels and posts and pins the best as possible for all trending
products that have high likelihood of converting to clicks and revenue". Until now every
generator took the best chart RANK, so a #1 game controller (1% commission) beat a #3 kitchen
gadget (4.5%).

    value = chance a visitor buys x what the sale pays

Chance to buy (weighted most: the Associates account needs 3 orders by ~2027-03-18, so an
order matters more than its size): price band, rating, review depth, chart position, season.
Pay: Amazon's standard rate for the category, or the Creator Connections rate when a
campaign we joined is running. The buy-chance weights are judgement, not measured: we have
too few orders to fit them. Replace them when the Orders report has data.

Rates: affiliate-program.amazon.com/help/node/topic/GRXPHT8U84RAYDXZ, read 2026-12-22.

    python3 automation/product_value.py [--top 25]
"""
from __future__ import annotations

import json
import math
import re
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOCIAL = ROOT / "social"

KITCHEN = re.compile(r"\b(kitchen|cutting board|knife|knives|air fryer|blender|cookware|pan|pans|skillet|"
                     r"bakeware|baking|spatula|tumbler|water bottle|mug|coffee|food storage|lunch|"
                     r"utensils?|measuring|can opener|strainer|colander|dutch oven|food scale|"
                     r"meal prep|ice (cube|maker)|peeler|juicer|whisk)\b", re.I)
# category -> rate. Anything not here that is a home/pet/sport/baby/toy/beauty item pays 3%.
RATES = [(re.compile(r"video game", re.I), .01), (re.compile(r"health|personal care|grocery|household", re.I), .01),
         (re.compile(r"\bbooks?\b|automotive", re.I), .045), (re.compile(r"kitchen", re.I), .045),
         (re.compile(r"fashion|clothing|shoes|jewelry|luggage|handbag", re.I), .04),
         (re.compile(r"\bpc\b|computer", re.I), .025)]
# Restocked on autopilot, not discovered in a feed: a pin rarely wins the sale.
RESTOCK = re.compile(r"\b(cat food|dog food|wet food|litter|diapers?|training pants|pee pads?|potty training|"
                     r"pull-ups|baby wipes|paper towels?|toilet paper|trash bags?|batteries|formula)\b", re.I)
# What shoppers look for by season (month-day ranges), as a mild push only.
SEASONS = [("12-20", "12-24", re.compile(r"gift|throw|blanket|candle|tumbler|game|toy|slipper|mug", re.I)),
           ("12-25", "12-31", re.compile(r"storage|organi[sz]|bins?\b|container|label|hanger|shelf|planner|"
                                         r"sheet|pillow|mattress|blanket|comforter|duvet|dumbbell|yoga|water bottle|meal prep|vacuum storage", re.I)),
           ("01-01", "02-05", re.compile(r"storage|organi[sz]|bins?\b|container|hanger|shelf|dumbbell|yoga|"
                                         r"resistance|walking pad|water bottle|meal prep|food scale|air fryer|"
                                         r"blender|sheet|pillow|mattress|heater|blanket", re.I))]


def _num(x) -> float:
    m = re.search(r"\d+(?:\.\d+)?", str(x or "").replace(",", ""))
    return float(m.group()) if m else 0.0


def _campaigns(today: date) -> dict:
    try:
        c = json.loads((SOCIAL / "creator_connections.json").read_text()).get("campaigns", [])
    except (OSError, ValueError):
        return {}
    return {x["asin"]: _num(x.get("rate")) / 100 for x in c
            if x.get("asin") and str(x.get("ends", "")) >= today.isoformat()}


_CC: dict = {}


def rate(item: dict, today: date | None = None) -> float:
    today = today or date.today()
    if today not in _CC:
        _CC[today] = _campaigns(today)
    cat, name = str(item.get("category") or ""), str(item.get("name") or item.get("product_name") or "")
    base = next((r for rx, r in RATES if rx.search(cat)), None)
    if base is None:
        base = .045 if KITCHEN.search(name) and not re.search(r"pet|baby|sport", cat, re.I) else .03
    return max(base, _CC[today].get(item.get("asin"), 0))


def buy_chance(item: dict, today: date | None = None) -> float:
    """0-1, relative. An impulse-priced, heavily reviewed, top-of-chart product scores near 1."""
    today = today or date.today()
    p = _num(item.get("price") or item.get("verified_price"))
    price = (.75 if p < 8 else 1.0 if p <= 30 else .85 if p <= 50 else .6 if p <= 100 else .35 if p <= 250 else .2)
    stars = _num(item.get("rating") or item.get("verified_stars")) or 4.4
    rating = min(max((stars - 3.9) / .8, .2), 1.0)
    reviews = _num(item.get("reviews") or item.get("verified_reviews"))
    proof = min(max(math.log10(max(reviews, 1)) / 5, .3), 1.0)        # 100k reviews = 1.0
    r = item.get("rank")
    rank = 1.0 if r in (None, 0) else 1 / (1 + (max(int(r), 1) - 1) * .04)
    name = str(item.get("name") or item.get("product_name") or "")
    md = today.strftime("%m-%d")
    season = next((1.25 for a, b, rx in SEASONS if a <= md <= b and rx.search(name)), 1.0)
    if RESTOCK.search(name):
        season *= .5
    # Christmas goods are over on 12/26, except what puts them away.
    if (md >= "12-26" or md <= "10-15") and re.search(r"ornament|christmas|santa|stocking stuffer", name, re.I) \
            and not re.search(r"storage|organi[sz]|\bbox\b|container", name, re.I):
        season *= .3
    return price * (.4 + .6 * rating) * (.4 + .6 * proof) * rank * season


def value(item: dict, today: date | None = None) -> float:
    """Ranking score. Pay counts at half strength (square root) so a pricey long shot never
    outranks something people actually buy on impulse."""
    pay = rate(item, today) * min(_num(item.get("price") or item.get("verified_price")) or 15, 300)
    return buy_chance(item, today) * math.sqrt(max(pay, .05))


# How often our free image tool gets the product right, from the picker's log. One plain piece of
# fabric (a blanket, a curtain, a rug, a sheet set on a bed) mostly passes. Drinkware, licensed
# prints and many-part gadgets fail 2-4 times each, and so does anything sold as a COUNT: on
# 2026-12-28 bins, boxes and multi-packs went 0 for 9 (3 bins drawn instead of 6, wrong lids).
# This is about drawing, NOT a niche filter: nothing is excluded, hard ones go later.
# 2026-12-29: clothing, clogs, appliances and skincare went 0 for 14 over two days (missing pockets,
# trim, vents, logos); mattress toppers 0 for 3 (quilting pattern). Slippers did work.
HARD = re.compile(r"\bclogs?\b|crocs|sneakers?|\bsocks?\b|sweat ?(pants?|shirts?)|hoodie|leggings|\btees?\b|t-shirt|\bshirts?\b|"
                  r"slow cooker|crock-?pot|air fryer|vacuum|carpet cleaner|moisturi[sz]er|serum|toothpaste|"
                  r"mattress topper|curtain (rod|light)|tumbler|water bottle|travel (coffee )?(cup|mug)|quencher|freesip|flip ?straw|canister|echo|"
                  r"tablet|book\b|trading card|golf ball|treats?\b|lotion|patches|chopper|blender|opener|"
                  r"thermometer|humidifier|heater|skillet|underwear|flying disc|launcher|cat (food|treat)|"
                  r"\btoys?\b|game\b|caddy|organizer|wire (storage|shel)|marvel|disney|spider|bluey|pok[eé]mon|"
                  r"\bbins?\b|\bbox(es)?\b|\btotes?\b|cubes?\b|containers?\b|beanie|\bcap\b|"
                  r"\b([3-9]|\d\d+)[- ]?(pack|pk|count|ct|pcs|pieces?)\b(?!.{0,12}sheet)|pack of|set of", re.I)
EASY = re.compile(r"sheet set|bed sheets?|blanket|\bthrow\b|comforter|duvet|quilt|curtain|\brugs?\b|bath mat|"
                  r"bedspread|coverlet|\brobe\b|mattress (pad|topper)", re.I)


def draws_well(item: dict) -> float:
    name = str(item.get("name") or item.get("product_name") or "")
    if re.search(r"sheet set|bed sheets?", name, re.I):     # "4 piece sheet set" is one made bed
        return 1.2
    # 2027-01-01: was .35 / 1.0 / 1.6. A 4.6x push towards fabric beat every real difference in
    # what sells and turned the feed into curtains. Now only a tie-breaker.
    return .7 if HARD.search(name) else 1.2 if EASY.search(name) else 1.0


def ranked(items: list[dict], today: date | None = None) -> list[dict]:
    return sorted(items, key=lambda i: -value(i, today))


if __name__ == "__main__":
    import sys
    n = int(sys.argv[sys.argv.index("--top") + 1]) if "--top" in sys.argv else 25
    items = json.loads((SOCIAL / "chart_now.json").read_text())["items"]
    for i in ranked(items)[:n]:
        print(f"{value(i):.2f}  buy {buy_chance(i):.2f}  {rate(i):.1%} of {i['price']:>8}  #{i['rank']:<3} "
              f"{i['category'][:18]:18} {i['name'][:60]}")

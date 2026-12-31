#!/usr/bin/env python3
"""fix_rating_pins.py — take star ratings, review claims and prices out of live pins, five a day.

Why (2026-12-29): Amazon's Program Policies 2(t) do not allow customer ratings or reviews, and
section 2 does not allow prices, unless they come through Amazon's API. About 219 live pins quote
them. Ian approved the edits 2026-12-30: five a day, most-viewed first, stop if views drop.

  plan   writes the new words for every pin to rating_pin_fix.json (no browser), so they can be
         read before anything is touched
  run    edits MAX_PER_RUN pins; only title, description and alt text, never the link or board
  --dry  with run: opens the first pins' edit forms and checks them, saves nothing

Safety: the edit form's title AND the start of its description must be the ones we posted.
Pauses when average views per pin fall below 85% of the best snapshot taken since the start.
Editing cannot change a pin's IMAGE; pins with a rating in the picture are listed in the ledger
("image_rating") for Ian to decide.

Ledger: ~/.ghp-engagement/rating_pin_fix.json
"""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "automation"))
import fix_price_pin_titles as fp  # noqa: E402
import post_pinterest as pp  # noqa: E402
from brand import scrub_prices  # noqa: E402
from content_quality_gate import RATING, fabrication_match, strip_ratings  # noqa: E402

LEDGER = fp.STATE / "rating_pin_fix.json"
START = "2026-12-30"
MAX_PER_RUN = 5
MAX_STALE_DAYS = 5          # pin_stats runs Sunday and Wednesday
END = "Amazon affiliate link, we may earn a commission at no extra cost to you."
STALE = re.compile(r"[^.!?]*\b(?:when we checked|prices? (?:ranges )?(?:were|was) accurate|christmas delivery|mid-december|"
                   r"price drops?|current pricing|current rating|review count)\b[^.!?]*[.!?]?\s*", re.I)
CLAIM = re.compile(r"\b(?:we|i)(?:'ve| have)? (?:tested|tried|used|love)\b|best[- ]sell|top[- ]sell|trending|"
                   r"guarantee|#1\b", re.I)


def log(msg: str) -> None:
    print(f"[rating-pins {datetime.now():%Y-%m-%d %H:%M}] {msg}", flush=True)


def load() -> dict:
    return json.loads(LEDGER.read_text()) if LEDGER.exists() else {"pins": {}, "log": []}


def save(led: dict) -> None:
    tmp = LEDGER.with_suffix(".tmp")
    tmp.write_text(json.dumps(led, indent=1, ensure_ascii=False))
    tmp.replace(LEDGER)


def patch(change) -> None:
    """Re-read, change, write under a lock: plan and run can be going at the same time."""
    import fcntl
    with open(LEDGER.with_suffix(".lock"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        led = load()
        change(led)
        save(led)


def todo_pins() -> list[dict]:
    q = json.loads(fp.QUEUE.read_text())
    return [e for e in q if e.get("posted_at") and
            RATING.search(f"{e.get('title') or ''} . {e.get('description') or ''}")]


def clean_title(t: str) -> str:
    t = scrub_prices(strip_ratings(t))
    t = re.sub(r"\s*[—–|-]\s*\$[\d.,]+\s*$|\s*(?:under|for|at)?\s*\$\d[\d.,]*", "", t, flags=re.I)
    return re.sub(r"\s{2,}", " ", t.replace("…", "")).strip(" ,|:-—–·")


def problem(title: str, desc: str, facts: str) -> str:
    text = f"{title} . {desc}"
    nums = set(re.findall(r"\d+", facts.replace(",", "")))
    extra = set(re.findall(r"\d+", text.replace(",", ""))) - nums
    return (f"numbers not in the facts {sorted(extra)}" if extra else
            "rating or review" if RATING.search(text) else
            "price" if "$" in text else
            "claim" if CLAIM.search(desc) or fabrication_match(desc) else
            "length" if not (120 <= len(desc) <= 480 and 12 <= len(title) <= 100) else "")


def new_words(e: dict, name: str) -> dict | None:
    """Title kept unless it carries a price or rating; description rewritten from the listing title."""
    from pinterest_pipeline import _claude_text
    title = clean_title(e["title"])
    old = STALE.sub("", scrub_prices(strip_ratings(e.get("description") or ""))).strip()
    if not name:                        # collages: several products, no single listing to check against
        facts = f"{title}. {old}"
        ask = (f"Pin title: {title}\nOld description: {old}\nIt is a collage, guide or how-to: keep what it teaches or collects.")
    else:
        facts = f"{name}. {title}"
        ask = f"Amazon listing title: {name}\nPin title: {title}"
    why = ""
    for _ in range(3):
        m = re.search(r"\{.*\}", _claude_text(
            ask + "\n\nWrite this Pinterest pin's description: 180-380 characters, 2-3 plain sentences saying what it is, "
            "who or what it suits, and its stated specs, in words a shopper would search for. Use ONLY the facts above. No "
            "prices, ratings, reviews, 'best-seller' or 'trending', no season or holiday, no first-hand claims, no promised results, no hype. "
            f"End exactly with: {END}\nAlso give alt text: under 120 characters, plainly what the picture really shows; read the "
            f"image file {(ROOT / (e.get('image_path') or 'x')).resolve()} for it, and leave out any rating or price printed on it. "
            'Reply ONLY JSON: {"description": "...", "alt": "..."}' + why, tools=True), re.S)
        try:
            v = json.loads(m.group()) if m else {}
        except ValueError:
            v = {}
        desc = re.sub(r"\s+", " ", str(v.get("description") or "")).strip()
        alt = re.sub(r"\s+", " ", str(v.get("alt") or title)).strip()[:300]
        bad = problem(title, desc, facts) or ("ending" if not desc.endswith(END) else "") or (
            "alt text" if RATING.search(alt) or "$" in alt else "")
        if not bad:
            return {"title": title, "description": desc, "alt": alt}
        why = f"\n\nYour last try was refused: {bad}."
    return None


def plan(limit: int) -> int:
    from concurrent.futures import ThreadPoolExecutor
    led = load()
    reg = json.loads((ROOT / "social" / "dm_keyword_registry.json").read_text())
    names: dict[str, str] = {}

    def walk(o):
        if isinstance(o, dict):
            a, n = o.get("asin"), o.get("product_name") or o.get("name") or o.get("title")
            if isinstance(a, str) and isinstance(n, str) and len(n) > len(names.get(a, "")):
                names[a] = n
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(reg)
    try:
        stats = json.loads((fp.STATE / "pin_stats.json").read_text())
    except (OSError, ValueError):
        stats = []
    views: dict[str, float] = {}
    for s in stats:
        views[s["title"]] = max(views.get(s["title"], 0), fp._n(s["views"]))
    pins = todo_pins()
    for e in pins:
        r = led["pins"].setdefault(e["id"], {"old_title": e["title"], "old_desc": e.get("description") or ""})
        r["views"] = views.get(e["title"][:70], 0)
        r["posted_at"] = e["posted_at"]
    def setup(L):
        for k, r in led["pins"].items():
            L["pins"].setdefault(k, {}).update({x: r[x] for x in ("old_title", "old_desc", "views", "posted_at")})
    patch(setup)
    want = sorted((e for e in pins if not led["pins"][e["id"]].get("new")),
                  key=lambda e: -led["pins"][e["id"]]["views"])[:limit]
    collage = lambda e: not e["id"].startswith(("pin-", "problem_fix"))    # how-tos, guides, collages: keep their point
    with ThreadPoolExecutor(3) as ex:
        for e, new in zip(want, ex.map(lambda e: new_words(e, "" if collage(e) else names.get(e.get("asin"), "") or e["title"]), want)):
            patch(lambda L: L["pins"][e["id"]].update(new=new))
            if new is None:
                log(f"{e['id']}: no safe wording found, will retry next plan")
    log(f"planned {sum(1 for r in load()['pins'].values() if r.get('new'))} of {len(pins)}")
    return 0


def reach_ok() -> tuple[bool, str]:
    rows = [json.loads(x) for x in fp.HISTORY.read_text().splitlines() if x.strip()]
    rows = [r for r in rows if len(r.get("pins") or []) >= 50 and r["date"] >= START]
    if not rows:
        return False, "no pin_stats snapshot since the start"
    if (datetime.now() - datetime.fromisoformat(rows[-1]["date"])).days > MAX_STALE_DAYS:
        return False, f"pin_stats stale (last {rows[-1]['date']})"
    avg = [sum(fp._n(p["views"]) for p in r["pins"]) / len(r["pins"]) for r in rows]
    if avg[-1] < 0.85 * max(avg):
        return False, f"views/pin {avg[-1]:.1f} is under 85% of {max(avg):.1f}"
    return True, f"views/pin {avg[-1]:.1f} (best since start {max(avg):.1f})"


def find_all(pg, titles: set[str]) -> dict[str, list[str]]:
    """title -> every /pin/<id>/ on our boards carrying it (two pins can share a title)."""
    pg.goto(f"https://www.pinterest.com/{fp.USER}/_saved/", wait_until="domcontentloaded", timeout=30000)
    time.sleep(8)
    boards = sorted({h for h in pg.evaluate("() => [...document.querySelectorAll('a')].map(a => a.getAttribute('href'))")
                     if h and h.startswith(f"/{fp.USER}/") and h.count("/") == 3
                     and not h.endswith(("_saved/", "_created/", "_profile/"))})
    found: dict[str, list[str]] = {}
    for b in boards:
        for attempt in (1, 2, 3):              # one slow board must not lose the whole scan
            try:
                pg.goto("https://www.pinterest.com" + b, wait_until="domcontentloaded", timeout=30000)
                break
            except Exception as ex:  # noqa: BLE001
                log(f"{b} attempt {attempt}: {str(ex)[:60]}")
                time.sleep(10)
        else:
            continue
        time.sleep(5)
        seen, still = set(), 0
        for _ in range(60):
            links = pg.evaluate(fp.PIN_LINKS)
            for href, lab in links:
                t = lab[:-len(" pin page")].strip() if lab.endswith(" pin page") else ""
                if t in titles and re.fullmatch(r"/pin/\d+/", href or "") and href not in found.setdefault(t, []):
                    found[t].append(href)
            new = {h for h, _ in links} - seen
            seen |= new
            still = still + 1 if not new else 0
            if still >= 3:
                break
            pg.mouse.wheel(0, 2500)
            time.sleep(1.2)
    return found


def squash(s: str) -> str:
    return re.sub(r"\W+", "", s or "").lower()


def edit(pg, href: str, r: dict, dry: bool) -> str:
    pg.goto("https://www.pinterest.com" + href, wait_until="domcontentloaded", timeout=30000)
    time.sleep(7)
    pg.locator("button[aria-label='More actions']").first.click()
    time.sleep(2)
    pg.locator("[data-test-id='pin-action-dropdown-edit-pin']").click()
    time.sleep(4)
    title = pg.locator("#TitleField")
    desc = pg.locator("[role=dialog] [contenteditable=true]").first
    if squash(title.input_value())[:75] != squash(r["old_title"])[:75]:
        return f"mismatch title: {title.input_value()[:60]!r}"
    if squash(desc.inner_text())[:50] != squash(r["old_desc"])[:50]:
        return f"mismatch description: {desc.inner_text()[:60]!r}"
    link = pg.locator("#WebsiteField").input_value()
    if dry:
        return f"dry ok, link {link[:60]}"
    n = r["new"]
    title.fill(n["title"])
    desc.click()
    pg.keyboard.press("Control+A")
    pg.keyboard.press("Delete")
    pg.keyboard.type(n["description"], delay=8)
    pg.locator("#AltTextField").fill(n["alt"])
    time.sleep(1)
    if pg.locator("#WebsiteField").input_value() != link:
        return "link changed in form, not saved"
    if squash(desc.inner_text()) != squash(n["description"]):
        return f"description did not take, not saved: {desc.inner_text()[:60]!r}"
    pg.locator("[role=dialog] button:has-text('Save')").last.click()
    time.sleep(6)
    # Read it back from the form, not the page: the page can show a cached copy.
    pg.goto("https://www.pinterest.com" + href, wait_until="domcontentloaded", timeout=30000)
    time.sleep(7)
    pg.locator("button[aria-label='More actions']").first.click()
    time.sleep(2)
    pg.locator("[data-test-id='pin-action-dropdown-edit-pin']").click()
    time.sleep(4)
    got = (pg.locator("#TitleField").input_value(), pg.locator("[role=dialog] [contenteditable=true]").first.inner_text(),
           pg.locator("#WebsiteField").input_value())
    if squash(got[0]) != squash(n["title"]) or squash(got[1]) != squash(n["description"]):
        return "saved but the old words are still there"
    return "ok" if got[2] == link else "LINK CHANGED after save"


def run(dry: bool) -> int:
    led = load()
    today = f"{datetime.now():%Y-%m-%d}"
    done_today = sum(1 for r in led["pins"].values() if str(r.get("at", "")).startswith(today) and r.get("status") == "ok")
    left = [(k, r) for k, r in led["pins"].items() if r.get("new") and not str(r.get("status", "")).startswith(("ok", "mismatch"))
            and int(r.get("tries", 0)) < 3]
    if not left:
        log("nothing left to edit")
        return 0
    if done_today >= MAX_PER_RUN and not dry:
        log(f"already edited {done_today} today")
        return 0
    ok, why = reach_ok()
    patch(lambda L: L["log"].append({"at": f"{datetime.now():%Y-%m-%dT%H:%M}", "reach": why, "go": ok}))
    if not ok:
        log(f"PAUSED: {why}")
        return 0
    log(f"{len(left)} left; {why}")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(pp.PROFILE_DIR), executable_path=pp.CHROMIUM_BIN, headless=False,
                                                   viewport={"width": 1400, "height": 1000}, locale="en-US")
        pg = ctx.new_page()
        pg.set_default_timeout(10000)
        if not led.get("scanned_at"):          # once: every pass over the boards counts as views
            hrefs = find_all(pg, {r["old_title"].strip() for _, r in led["pins"].items()})
            led["hrefs"] = hrefs
            patch(lambda L: L.update(hrefs=hrefs, scanned_at=today))
            log(f"found {len(hrefs)} of {len({r['old_title'] for r in led['pins'].values()})} titles on our boards")
        used = {r.get("href") for r in led["pins"].values() if r.get("status") == "ok"}
        left.sort(key=lambda kr: (-kr[1].get("views", 0), kr[1]["posted_at"]), reverse=False)
        n = done_today
        for k, r in left:
            if n >= MAX_PER_RUN:
                break
            cands = [h for h in led["hrefs"].get(r["old_title"].strip(), []) if h not in used]
            if not cands:
                r["status"] = "not on our boards"
                patch(lambda L: L["pins"][k].update(status="not on our boards", tries=3))
                continue
            res = ""
            for h in cands:
                try:
                    res = edit(pg, h, r, dry)
                except Exception as ex:  # noqa: BLE001  one bad pin never stops the job
                    res = f"error: {str(ex)[:140]}"
                r["href"] = h
                if not res.startswith("mismatch"):
                    break
            log(f"{k} {r['href']}: {res} -> {r['new']['title']}")
            n += 1
            if not dry:
                r.update(status=res, at=f"{datetime.now():%Y-%m-%dT%H:%M}", tries=int(r.get("tries", 0)) + 1)
                used.add(r["href"])
                patch(lambda L: L["pins"][k].update({x: r[x] for x in ("status", "at", "tries", "href")}))
                if res.startswith("LINK"):
                    log("STOP: a link changed")
                    break
            time.sleep(20)
        ctx.close()
    return 0


if __name__ == "__main__":
    if "plan" in sys.argv:
        nums = [int(a) for a in sys.argv if a.isdigit()]
        raise SystemExit(plan(nums[0] if nums else 999))
    raise SystemExit(run("--dry" in sys.argv))

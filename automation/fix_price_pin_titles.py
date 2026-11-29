#!/usr/bin/env python3
"""fix_price_pin_titles.py — take exact prices out of 16 live pins, two a day.

Why (2026-11-29): pins posted Aug-Sep 2026 have titles like "Price drop $13.99 -> $10.99: ..."
and descriptions like "this was $13.99 on 2026-08-02 ...". Those prices are months old;
Amazon Associates does not allow showing a price that may no longer be current. Since then
the pipeline only writes price bands ("under $15").

How, without repeating September: editing many live pins at once (links + boards, Sep 23 -
Oct 9) took impressions to ~0 for two weeks. So this job:
  * edits ONLY title, description and alt text. Never the link, never the board.
  * at most MAX_PER_RUN pins a day (cron, once daily).
  * checks the pin's current title matches the one we posted before touching it.
  * pauses itself if average views per pin (pin_stats.py, nightly) fall below 85% of the
    best of the previous 7 snapshots, and writes why to the ledger.
The pin IMAGE still shows the old price (an existing pin's image cannot be changed).

Ledger (outside the repo, the daily-loop resets the repo): ~/.ghp-engagement/price_pin_fix.json
Run (Pi):  xvfb-run -a ~/.ghp-engagement/venv/bin/python automation/fix_price_pin_titles.py [--dry]
"""
from __future__ import annotations

import json
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "automation"))
import post_pinterest as pp  # noqa: E402
from brand import price_band  # noqa: E402

USER = "goldenhomeprojectllc"
QUEUE = ROOT / "social" / "pinterest_queue.json"
STATE = Path.home() / ".ghp-engagement"
LEDGER = STATE / "price_pin_fix.json"
HISTORY = STATE / "pin_stats_history.jsonl"
MAX_PER_RUN = 2
OLD = re.compile(r"^Price drop \$([\d.]+) -> \$([\d.]+):\s*")
PIN_LINKS = """() => [...document.querySelectorAll("a[href*='/pin/']")]
  .map(a => [a.getAttribute('href'), (a.getAttribute('aria-label') || '')])"""


def log(msg: str) -> None:
    print(f"[price-pins {datetime.now():%Y-%m-%d %H:%M}] {msg}", flush=True)


def _n(x) -> float:
    x = str(x).replace(",", "")
    try:
        return float(x.rstrip("kK")) * (1000 if x[-1:].lower() == "k" else 1)
    except ValueError:
        return 0.0


def reach_ok() -> tuple[bool, str]:
    """Average views per pin vs the best of the 7 snapshots before it."""
    try:
        rows = [json.loads(l) for l in HISTORY.read_text().splitlines() if l.strip()]
    except OSError:
        return False, "no pin_stats history"
    rows = [r for r in rows if r.get("pins")]
    if len(rows) < 8:
        return False, "fewer than 8 pin_stats snapshots"
    last = rows[-1]
    if (datetime.now() - datetime.fromisoformat(last["date"])).days > 2:
        return False, f"pin_stats stale (last {last['date']})"
    avg = lambda r: sum(_n(p["views"]) for p in r["pins"]) / len(r["pins"])
    now, best = avg(last), max(avg(r) for r in rows[-8:-1])
    if now < 0.85 * best:
        return False, f"views/pin {now:.1f} < 85% of recent best {best:.1f}"
    return True, f"views/pin {now:.1f} (recent best {best:.1f})"


def new_text(e: dict) -> dict:
    m = OLD.match(e["title"])
    rest = OLD.sub("", e["title"])
    rest = re.sub(r",?\s*\$\d+\.\d\d\b", "", rest).strip(" ,|:-")
    last = rest.rsplit(" ", 1)[-1].strip(",.")
    words = set(re.findall(r"[\w.]+", (e.get("description") or "").lower()))
    cut = len(e["title"]) >= 99 and not re.search(r"\$\d+\.\d\d$", e["title"])
    if cut and last.lower() not in words:   # posted with a hard 100-char cut: half word
        rest = rest.rsplit(" ", 1)[0]
    # generic board phrases glued on by the old template say nothing about the product
    rest = re.sub(r"^Home Organization Ideas:\s*", "", rest)
    rest = re.sub(r":\s*(Home( Organi\w*)?|Bedroom Storage & Bedding)$", "", rest)
    for _ in range(3):
        rest = re.sub(r"\s+(for|with|and|&|-|—|\|)$", "", rest).strip(" ,|:-")
    band = price_band(m.group(2)) if m else ""
    if band and "under $" not in rest.lower():
        room = 100 - len(band) - 3
        if len(rest) > room:
            rest = rest[:room].rsplit(" ", 1)[0].rstrip(" ,|:-&")
        title = f"{rest} | {band}"
    else:
        title = rest[:100]
    desc = re.sub(r"^Tracked daily:.*?check the live listing\.\s*", "", e.get("description") or "")
    desc = re.sub(r"\$\d+\.\d\d", "", desc).strip()
    lead = rest + (f", {band.lower()}" if band and "under $" not in rest.lower() else "") + ". "
    desc = (lead + "Price ranges change often; check the live listing. " + desc)[:480].rsplit(" ", 1)[0]
    return {"title": title, "description": desc, "alt": rest[:300]}


def find_pins(pg, wanted: set[str]) -> dict[str, str]:
    """title -> /pin/<id>/ by reading our own board pages (aria-label = '<title> pin page')."""
    pg.goto(f"https://www.pinterest.com/{USER}/_saved/", wait_until="domcontentloaded", timeout=30000)
    time.sleep(8)
    boards = sorted({h for h in pg.evaluate(
        "() => [...document.querySelectorAll('a')].map(a => a.getAttribute('href'))")
        if h and h.startswith(f"/{USER}/") and h.count("/") == 3
        and not h.endswith(("_saved/", "_created/", "_profile/"))})
    found: dict[str, str] = {}
    for b in boards + [f"/{USER}/_created/"]:
        pg.goto("https://www.pinterest.com" + b, wait_until="domcontentloaded", timeout=30000)
        time.sleep(6)
        seen, still = set(), 0
        for _ in range(60):                      # big boards hold 250+ pins
            links = pg.evaluate(PIN_LINKS)
            for href, lab in links:
                t = lab[:-len(" pin page")] if lab.endswith(" pin page") else ""
                if t in wanted and re.fullmatch(r"/pin/\d+/", href or ""):
                    found.setdefault(t, href)
            if wanted <= found.keys():
                return found
            new = {h for h, _ in links} - seen
            seen |= new
            still = still + 1 if not new else 0
            if still >= 3:                       # bottom of the board
                break
            pg.mouse.wheel(0, 2500)
            time.sleep(1.5)
    return found


def edit_pin(pg, href: str, old_title: str, txt: dict, dry: bool) -> str:
    pg.goto("https://www.pinterest.com" + href, wait_until="domcontentloaded", timeout=30000)
    time.sleep(7)
    pg.locator("button[aria-label='More actions']").first.click()
    time.sleep(2)
    pg.locator("[data-test-id='pin-action-dropdown-edit-pin']").click()
    time.sleep(4)
    title = pg.locator("#TitleField")
    if title.input_value().strip() != old_title.strip():       # identity, not provenance
        return f"title mismatch: {title.input_value()[:60]!r}"
    link_before = pg.locator("#WebsiteField").input_value()
    if dry:
        pg.keyboard.press("Escape")
        return "dry"
    title.fill(txt["title"])
    desc = pg.locator("[role=dialog] [contenteditable=true]").first
    desc.click()
    pg.keyboard.press("Control+A")
    pg.keyboard.press("Delete")
    pg.keyboard.type(txt["description"], delay=8)
    pg.locator("#AltTextField").fill(txt["alt"])
    time.sleep(1)
    got_desc = desc.inner_text().strip()
    if pg.locator("#WebsiteField").input_value() != link_before:
        return "link changed in form - aborted"
    if "$" in got_desc.replace("under $", "").replace("Under $", "") or len(got_desc) < 40:
        return f"description did not take: {got_desc[:60]!r}"
    pg.locator("[role=dialog] button:has-text('Save')").last.click()
    time.sleep(5)
    pg.goto("https://www.pinterest.com" + href, wait_until="domcontentloaded", timeout=30000)
    time.sleep(6)
    body = pg.locator("body").inner_text()
    if txt["title"][:40] not in body or "Price drop $" in body:
        return "saved but new title not visible"
    return "ok"


def main() -> int:
    dry = "--dry" in sys.argv
    ledger = json.loads(LEDGER.read_text()) if LEDGER.exists() else {"pins": {}, "log": []}
    queue = json.loads(QUEUE.read_text())
    todo = [e for e in queue if e.get("posted_at") and OLD.match(e.get("title") or "")
            and ledger["pins"].get(e["id"], {}).get("status") != "ok"]
    if not todo:
        log("all price pins fixed - nothing to do")
        return 0
    today = datetime.now().strftime("%Y-%m-%d")
    if sum(1 for r in ledger["pins"].values() if str(r.get("at", "")).startswith(today)
           and r.get("status") not in ("dry", "not found on boards")) >= MAX_PER_RUN:
        log(f"already edited {MAX_PER_RUN} today - next run tomorrow")
        return 0
    ok, why = reach_ok()
    ledger["log"].append({"at": datetime.now().isoformat(timespec="minutes"), "reach": why,
                          "go": ok})
    if not ok:
        log(f"PAUSED: {why}")
        LEDGER.write_text(json.dumps(ledger, indent=1))
        return 0
    log(f"{len(todo)} left; {why}")
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(pp.PROFILE_DIR), executable_path=pp.CHROMIUM_BIN, headless=False,
            viewport={"width": 1400, "height": 1000}, locale="en-US")
        pg = ctx.new_page()
        pg.set_default_timeout(10000)
        known = {e["title"]: ledger["pins"].get(e["id"], {}).get("href") for e in todo}
        missing = {t for t, h in known.items() if not h}
        if missing:
            for t, h in find_pins(pg, missing).items():
                known[t] = h
            for e in todo:                       # remember every href found, not just today's
                if known.get(e["title"]):
                    ledger["pins"].setdefault(e["id"], {})["href"] = known[e["title"]]
            log(f"found {sum(1 for h in known.values() if h)} of {len(known)} on our boards")
        done = 0
        for e in todo:
            if done >= MAX_PER_RUN:
                break
            href = known.get(e["title"])
            rec = ledger["pins"].setdefault(e["id"], {})
            rec["href"] = href
            if not href:
                rec["status"] = "not found on boards"
                log(f"{e['id']}: not found on our boards")
                continue
            txt = new_text(e)
            try:
                res = edit_pin(pg, href, e["title"], txt, dry)
            except Exception as ex:   # one bad pin never stops the job, and never retries in a loop
                res = f"error: {str(ex)[:120]}"
            rec.update(status=res, new_title=txt["title"], at=datetime.now().isoformat(timespec="minutes"))
            log(f"{e['id']} {href}: {res} -> {txt['title']}")
            done += 1
            time.sleep(20)
        ctx.close()
    LEDGER.write_text(json.dumps(ledger, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

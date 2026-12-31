#!/usr/bin/env python3
"""delete_bad_pins.py — delete the live pins Ian approved for deletion, MAX_PER_RUN a day.

Ian, 2026-12-31: "yes clean up old bad posts and pins" (asked: permanently delete about 99 bad pins,
a few a day). The list is fixed: 93 pins with a star rating printed in the picture, 3 with an empty box
instead of a photo, 1 torn curtain. Each picture was looked at. Nothing is ever added by code.

A pin is deleted only if BOTH its title is one we gave it AND its picture matches our file.
Everything needed to post it again (words, link, picture path) is already in pinterest_queue.json.

  scan   find the pins on our boards once (no changes)
  run    delete up to MAX_PER_RUN    --dry: check title and picture, delete nothing

Ledger: ~/.ghp-engagement/delete_pins.json {"pins": {queue id: {...}}, "hrefs": {title: [/pin/..]}}
"""
from __future__ import annotations

import io
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "automation"))
import fix_price_pin_titles as fp  # noqa: E402
import fix_rating_pins as fr  # noqa: E402
import post_pinterest as pp  # noqa: E402

LEDGER = fp.STATE / "delete_pins.json"
MAX_PER_RUN = 8
MAX_DIFF = 9.0              # mean grey difference; the same picture recompressed is about 1-3


def log(msg: str) -> None:
    print(f"[delete-pins {datetime.now():%Y-%m-%d %H:%M}] {msg}", flush=True)


def save(led: dict) -> None:
    tmp = LEDGER.with_suffix(".tmp")
    tmp.write_text(json.dumps(led, indent=1, ensure_ascii=False))
    tmp.replace(LEDGER)


def grey(img: Image.Image) -> list[int]:
    return list(img.convert("L").resize((40, 60)).getdata())


def picture_diff(pg, path: str) -> float:
    srcs = pg.evaluate("""() => [...document.querySelectorAll('img')].filter(i => /pinimg/.test(i.src))
        .map(i => [i.src, i.getBoundingClientRect().width]).sort((a, b) => b[1] - a[1]).map(x => x[0]).slice(0, 1)""")
    if not srcs:
        return 999.0
    got = grey(Image.open(io.BytesIO(pg.request.get(srcs[0]).body())))
    ours = grey(Image.open(ROOT / path))
    return sum(abs(a - b) for a, b in zip(got, ours)) / len(ours)


def one(pg, href: str, r: dict, dry: bool) -> str:
    pg.goto("https://www.pinterest.com" + href, wait_until="domcontentloaded", timeout=30000)
    time.sleep(7)
    diff = picture_diff(pg, r["image_path"])
    if diff > MAX_DIFF:
        return f"mismatch picture ({diff:.1f})"
    pg.locator("button[aria-label='More actions']").first.click()
    time.sleep(2)
    pg.locator("[data-test-id='pin-action-dropdown-edit-pin']").click()
    time.sleep(4)
    title = pg.locator("#TitleField").input_value()
    if fr.squash(title)[:75] not in {fr.squash(t)[:75] for t in r["titles"]}:
        return f"mismatch title: {title[:60]!r}"
    if dry:
        n = pg.locator("[role=dialog] button:has-text('Delete')").count()
        return f"dry ok, picture {diff:.1f}, delete buttons {n}"
    pg.locator("[role=dialog] button:has-text('Delete')").first.click()
    time.sleep(3)
    pg.screenshot(path="/tmp/delete_confirm.png")
    pg.locator("[role=dialog] button:has-text('Delete'), [role=alertdialog] button:has-text('Delete')").last.click()
    time.sleep(7)
    pg.goto("https://www.pinterest.com" + href, wait_until="domcontentloaded", timeout=30000)
    time.sleep(7)
    body = fr.squash(pg.locator("body").inner_text())
    still = any(fr.squash(t)[:40] in body for t in r["titles"])
    return "deleted" if not still else "delete clicked but the pin is still there"


def main() -> int:
    led = json.loads(LEDGER.read_text())
    dry, scan, today = "--dry" in sys.argv, "scan" in sys.argv, f"{datetime.now():%Y-%m-%d}"
    left = [(k, r) for k, r in led["pins"].items() if r.get("status") != "deleted" and int(r.get("tries", 0)) < 2]
    room = MAX_PER_RUN - sum(1 for r in led["pins"].values()
                             if r.get("status") == "deleted" and str(r.get("at", "")).startswith(today))
    if not left or (room <= 0 and not dry and not scan):
        log("nothing to delete" if not left else "already did today's share")
        return 0
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(str(pp.PROFILE_DIR), executable_path=pp.CHROMIUM_BIN, headless=False,
                                                   viewport={"width": 1400, "height": 1000}, locale="en-US")
        pg = ctx.new_page()
        pg.set_default_timeout(10000)
        if scan or not led.get("hrefs"):
            led["hrefs"] = fr.find_all(pg, {t.strip() for r in led["pins"].values() for t in r["titles"]})
            save(led)
            n = sum(1 for r in led["pins"].values() if any(led["hrefs"].get(t.strip()) for t in r["titles"]))
            log(f"found {n} of {len(led['pins'])} pins on our boards")
        if scan:
            ctx.close()
            return 0
        used, bad, n = {r.get("href") for r in led["pins"].values() if r.get("status") == "deleted"}, 0, 0
        for k, r in left:
            if n >= (2 if dry else room) or bad >= 3:
                break
            cands = [h for t in r["titles"] for h in led["hrefs"].get(t.strip(), []) if h not in used]
            res, href = "not on our boards", ""
            for h in dict.fromkeys(cands):
                href = h
                try:
                    res = one(pg, h, r, dry)
                except Exception as ex:  # noqa: BLE001  one bad pin never stops the job
                    res = f"error: {str(ex)[:140]}"
                if not res.startswith("mismatch"):
                    break
            log(f"{k} {href}: {res}")
            if cands:
                n += 1
            if not dry:
                r.update(status=res, at=f"{datetime.now():%Y-%m-%dT%H:%M}", tries=int(r.get("tries", 0)) + 1, href=href)
                save(led)
                bad = bad + 1 if res.startswith(("error", "delete clicked")) else 0
                if res == "deleted":
                    used.add(href)
            if cands:
                time.sleep(25)
        ctx.close()
    if bad >= 3:
        log("STOP: three problems in a row")
    log(f"{sum(1 for r in led['pins'].values() if r.get('status') != 'deleted')} left")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

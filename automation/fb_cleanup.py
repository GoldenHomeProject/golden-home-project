#!/usr/bin/env python3
"""fb_cleanup.py — repair the words of old Facebook page posts, MAX_PER_RUN a day.

2026-12-30 audit of 332 posts: 155 link with a tag from a closed Amazon account (pays nothing), 180+
quote exact prices or star ratings Amazon does not allow, 24 tell first-person product stories
nobody lived. Ian, 12/30: "fix everything for the website, Instagram, Pinterest, YouTube, Facebook".
Only the text is changed; the picture or video, date and link targets stay.

  plan     read every post, write old and new text to ~/.ghp-engagement/fb_cleanup.json (changes nothing)
  run [N]  apply up to N planned edits, checking each by reading it back
  hide [N] take posts marked "hide" off the page (dead products, rating headlines, invented stories;
           Ian said yes 2026-12-31). Nothing is deleted.
  unhide ID  put one back. Only timeline_visibility=forced_allow works; "normal" on a hidden post errors.
"""
from __future__ import annotations

import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "automation"))
import fb_gift_push as fb  # noqa: E402
from brand import scrub_prices  # noqa: E402
from content_quality_gate import RATING, strip_ratings  # noqa: E402

LEDGER = Path.home() / ".ghp-engagement" / "fb_cleanup.json"
MAX_PER_RUN = 40
DEAD = re.compile(r"([?&]tag=)(?:goldenhomep06-20|ghpyoutube0e-20|ghppinterest0e-20)")
STORY = re.compile(r"\b(?:I|we)(?:'ve| have)? (?:tested|tried|used|bought|love|wish|spent|saw|found|swear|stopped|kept|want)\b|"
                   r"\bmy (?:mattress|neck|kitchen|cabinet|bathroom|pillow|closet|home|patio|parents)\b|\bMade Me\b", re.I)
PRICE = re.compile(r"\$\s?\d")
LINK = re.compile(r"https?://\S+")
DISCLOSE = "As an Amazon Associate we earn from qualifying purchases."


def tok() -> str:
    return json.loads(fb.TOKENS.read_text())["page_access_token"]


def tidy(t: str) -> str:
    t = DEAD.sub(r"\1goldenhomep0a-20", t)
    links = LINK.findall(t)
    for i, u in enumerate(links):                      # never let a cleaner touch a link
        t = t.replace(u, f"\x00{i}\x00", 1)
    t = re.sub(r"\s*(?:[—–|·-]\s*)?(?:(?:now|only|just|for|at|under)\s+)?\$\s?\d[\d,.]*(?:\s*[-–]\s*\$?\d[\d,.]*)?", "", t, flags=re.I)
    t = scrub_prices(strip_ratings(t))
    t = re.sub(r"\s*Ships fast from Amazon\.", "", t)
    t = re.sub(r"[ \t]+[—–-]?[ \t]*$", "", t, flags=re.M)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    for i, u in enumerate(links):
        t = t.replace(f"\x00{i}\x00", u)
    if "amazon.com" in t and not re.search(r"Amazon Associate|affiliate", t, re.I):
        t += f"\n\n{DISCLOSE}"
    return t


def unstory(t: str) -> str | None:
    from pinterest_pipeline import _claude_text
    for _ in range(3):
        out = _claude_text(
            "Rewrite this Facebook post. It tells a personal story nobody lived, so remove every first-person experience, "
            "test, before/after and health or result claim. Keep it short and useful: one plain question or line a shopper "
            "relates to, then what the product is, using only product facts already in the post. Keep every URL exactly as "
            "written, in the same order, each next to its product. Keep any 'Comment WORD' line, the affiliate disclosure and "
            "hashtags. No prices, ratings, 'best', or promises. Reply with ONLY the finished post, no preface.\n\nPOST:\n" + t).strip()
        if (LINK.findall(out) == LINK.findall(t) and 60 < len(out) < 2500 and not STORY.search(LINK.sub("", out))
                and not PRICE.search(out) and not RATING.search(out)
                and re.search(r"Amazon Associate|affiliate", out, re.I)):
            return out
    return None


def plan() -> int:
    from concurrent.futures import ThreadPoolExecutor
    posts, url, k = [], f"{fb.GRAPH}/{fb.PAGE_ID}/posts", {"fields": "id,message,created_time,permalink_url", "limit": 100,
                                                          "access_token": tok()}
    while url:
        r = requests.get(url, params=k, timeout=40).json()
        posts += r.get("data", [])
        url, k = (r.get("paging") or {}).get("next"), {}
    led = json.loads(LEDGER.read_text()) if LEDGER.exists() else {}
    story = []
    for p in posts:
        old = p.get("message") or ""
        new = tidy(old)
        if p["id"] in led and led[p["id"]].get("status"):
            continue
        if STORY.search(LINK.sub("", new)):
            story.append((p, old, new))
        elif new != old:
            led[p["id"]] = {"date": p["created_time"][:10], "url": p.get("permalink_url"), "old": old, "new": new}
    with ThreadPoolExecutor(3) as ex:
        for (p, old, _), new in zip(story, ex.map(lambda s: unstory(s[2]), story)):
            led[p["id"]] = {"date": p["created_time"][:10], "url": p.get("permalink_url"), "old": old, "new": new, "story": True}
    LEDGER.write_text(json.dumps(led, indent=1, ensure_ascii=False))
    print(f"[fb-cleanup] {len(posts)} posts; {len(led)} need new words; stories {len(story)}, "
          f"unresolved {sum(1 for r in led.values() if not r['new'])}")
    return 0


def run(n: int) -> int:
    led = json.loads(LEDGER.read_text())
    t, bad = tok(), 0
    todo = sorted((k for k, r in led.items() if r.get("new") and not r.get("status")),
                  key=lambda k: (not led[k].get("story"), not DEAD.search(led[k]["old"]), led[k]["date"]))[:n]
    for k in todo:
        r = led[k]
        now = requests.get(f"{fb.GRAPH}/{k}", params={"fields": "message", "access_token": t}, timeout=30).json()
        if now.get("message") != r["old"]:
            r["status"] = "changed or gone, left alone"
        else:
            a = requests.post(f"{fb.GRAPH}/{k}", data={"message": r["new"], "access_token": t}, timeout=40).json()
            got = requests.get(f"{fb.GRAPH}/{k}", params={"fields": "message", "access_token": t}, timeout=30).json()
            same = re.sub(r"\s+", " ", got.get("message") or "") == re.sub(r"\s+", " ", r["new"])
            r["status"] = "ok" if same else f"failed: {str((a.get('error') or {}).get('message') or a)[:140]}"
        r["at"] = f"{datetime.now():%Y-%m-%dT%H:%M}"
        LEDGER.write_text(json.dumps(led, indent=1, ensure_ascii=False))
        bad = bad + 1 if r["status"].startswith("failed") else 0
        if bad >= 3:
            print("[fb-cleanup] three failures in a row, stopping:", r["status"])
            return 1
        time.sleep(8)
    left = sum(1 for r in led.values() if r.get("new") and not r.get("status"))
    print(f"[fb-cleanup {datetime.now():%F %H:%M}] edited {sum(1 for k in todo if led[k]['status'] == 'ok')} of {len(todo)}; {left} left")
    return 0


def visible(k: str, t: str, value: str | None = None) -> bool | None:
    """Set (optionally) and read a post's place on the page. None = could not read it."""
    if value:
        requests.post(f"{fb.GRAPH}/{k}", data={"timeline_visibility": value, "access_token": t}, timeout=40)
    hid = requests.get(f"{fb.GRAPH}/{k}", params={"fields": "is_hidden", "access_token": t}, timeout=30).json().get("is_hidden")
    return None if hid is None else not hid


def hide(n: int) -> int:
    led, t, bad, done = json.loads(LEDGER.read_text()), tok(), 0, 0
    for k in [k for k, r in led.items() if r.get("hide") and not r.get("hidden")][:n]:
        ok = visible(k, t, "hidden") is False
        led = json.loads(LEDGER.read_text())
        if ok:
            led[k].update(hidden=f"{datetime.now():%Y-%m-%dT%H:%M}", status="hidden")
        LEDGER.write_text(json.dumps(led, indent=1, ensure_ascii=False))
        done, bad = done + ok, 0 if ok else bad + 1
        if bad >= 3:
            print("[fb-cleanup] three hides in a row did not take, stopping at", k)
            break
        time.sleep(12)
    left = sum(1 for r in led.values() if r.get("hide") and not r.get("hidden"))
    print(f"[fb-cleanup {datetime.now():%F %H:%M}] hid {done}; {left} left to hide")
    return 0


if __name__ == "__main__":
    if "unhide" in sys.argv:
        key = sys.argv[-1]
        back = visible(key, tok(), "forced_allow")
        print(key, "back on the page" if back else "still hidden or unreadable")
        raise SystemExit(0 if back else 1)
    if "hide" in sys.argv:
        nums = [int(x) for x in sys.argv[1:] if x.isdigit()]
        raise SystemExit(hide(nums[0] if nums else 99))
    if "plan" in sys.argv:
        raise SystemExit(plan())
    nums = [int(x) for x in sys.argv[1:] if x.isdigit()]
    raise SystemExit(run(nums[0] if nums else MAX_PER_RUN))

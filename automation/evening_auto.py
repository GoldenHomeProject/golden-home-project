#!/usr/bin/env python3
"""evening_auto.py — keeps BOTH daily video slots (noon, evening) filled, no hand-written list.

Ian 2026-12-22: retire the old noon reels, make a second product video a day, and favour
products likely to convert. So: two slots a day; products ordered by product_value.py
(chance to buy x what the sale pays); photos are tall (<ASIN>v.jpg) and the video fills the
screen (full_reel.py).

Ian 2026-12-04: "yes automate the products". Until now the evening reels came from a
list typed into ~/studio-test/evening_batch.py, which ran out on 12/8.

Runs every morning on the Pi (after chart_scan 05:40 and the 06:10 pins). Two stages:

  PICK   for each of the next LEAD days with no evening video and nothing queued: take the
         best-ranked product on today's charts (social/chart_now.json: 4.5+ stars, 5k+
         reviews, $5-35, in our categories) that has not had an evening video in 45 days
         and whose generic look AI renders accurately (no branded drinkware/electronics:
         FLUX invents handles and buttons). Claude writes the copy from the listing title
         only; FLUX.2 renders the product photo (judged by Claude, as for pins) into
         social/video_refs/<ASIN>.jpg; everything goes into social/evening_queue.json.
         The Mac's 01:20 LTX job picks the new photo up that night.
  RENDER queued entries whose LTX clips have arrived (or that are due tomorrow, which then
         fall back to Wan / parallax) become motion videos via motion_post, with the
         voiceover on every other one, and are written into social/reel_v2_schedule.json
         for the daily poster's evening slot.

  python3 automation/evening_auto.py [--dry-run] [--pick-only] [--render-only]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOCIAL = ROOT / "social"
sys.path.insert(0, str(ROOT / "automation"))
import product_value  # noqa: E402

SCHED = SOCIAL / "reel_v2_schedule.json"
QUEUE = SOCIAL / "evening_queue.json"
CHART = SOCIAL / "chart_now.json"
CC = SOCIAL / "creator_connections.json"
REFS = SOCIAL / "video_refs"
MOTION = SOCIAL / "reels" / "motion"
LTX_CLIPS = Path.home() / ".ghp-ltx" / "clips"
SLOTS = ("noon", "evening")
FIRST = 1           # first day to fill; --today sets 0
LEAD = 3            # prepare this many days ahead (the Mac needs one night for LTX clips)
REPEAT_DAYS = 45
# 2026-12-09: the AVOID list (drinkware, electronics, appliances, candles...) is gone.
# Ian: "GHP should promote anything that is selling to make money" / "find any trending
# products". Those were exactly the top sellers. product_pin_ai's Claude judge still
# rejects a render that doesn't look like the product, and captions say "styled render".
DIS = ("\n\nShown here as a styled render; check the listing for details.\n\n"
       "#ad As an Amazon Associate we earn from qualifying purchases.\n\n")


def _load(p: Path, default):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


from brand import SHOW_BANDS, SHOW_PRICES  # noqa: E402


def band(price: str) -> str:
    try:
        v = float(re.sub(r"[^\d.]", "", price))
    except ValueError:
        return ""
    # any price (Ian 2026-11-30): bands go past $50 instead of dropping the product
    for cap in (10, 15, 20, 25, 30, 35, 40, 50, 75, 100, 150, 200, 300, 500, 1000, 1500):
        if v < cap:
            return f"under ${cap}"
    return ""


def slot_key(d: str, slot: str) -> str:
    """Schedule key. Noon entries use the bare date: github_daily_poster.pick_v2_entry."""
    return f"{d} evening" if slot == "evening" else d


def recent_asins(sched: dict, queue: list, today: date) -> set:
    cut = (today - timedelta(days=REPEAT_DAYS)).isoformat()
    out = {q["asin"] for q in queue}
    for v in sched.values():
        if v.get("date", "") >= cut:
            out |= {p.get("asin") for p in v.get("products", [])}
    return out


def campaign_items(today: date) -> list[dict]:
    """Accepted Creator Connections campaigns (social/creator_connections.json) still
    running, as chart-shaped items with rank 0 so they go first. Ian 2026-12-11: "join it
    and use it to earn revenue" -- these pay an extra campaign commission on top of the
    normal rate. Only proven sellers are added there (1,000+ reviews, same bar as charts)."""
    out = []
    for c in _load(CC, {}).get("campaigns", []):
        if c.get("asin") and c.get("ends", "") >= today.isoformat():
            out.append({"asin": c["asin"], "name": c["name"], "price": c["price"],
                        "category": c.get("category", "Gifts"), "rank": 0, "source": "campaign",
                        "reviews": c.get("reviews"), "rating": c.get("rating")})
    return out


def candidates(today: date, sched: dict, queue: list) -> list[dict]:
    items = campaign_items(today) + _load(CHART, {}).get("items", [])
    seen = recent_asins(sched, queue, today)
    # On a chart today or yesterday: the video posts up to two days later and trend_gate allows three.
    fresh = (today - timedelta(days=1)).isoformat()
    ok = [i for i in items if i.get("asin") and i["asin"] not in seen and band(i.get("price", ""))
          and str(i.get("seen") or today) >= fresh]
    # Most likely to earn first (product_value.py, 2026-12-22; it was chart rank). Variety: the
    # same KIND of item (last word of the plain name) as one of the last six videos waits.
    from pinterest_pipeline import product_kind
    kinds = {product_kind(q["name"]) for q in sorted(queue, key=lambda q: q["date"])[-6:]} - {""}
    # A repeated kind is marked down, not sent to the back: the absolute rule left only things we
    # cannot draw (2026-12-28: 12 tries, 0 usable). 2027-01-01: .6 on the last word of the name
    # still gave three curtain videos in six days; .3 on the product type.
    return sorted(ok, key=lambda i: -product_value.value(i, today) * product_value.draws_well(i)
                  * (.3 if product_kind(i["name"]) in kinds else 1))


def write_copy(item: dict) -> dict | None:
    """Copy from the listing title ONLY (facts gate): no stats, features or claims the
    title does not state. Validated before use."""
    from pinterest_pipeline import _claude_text
    # 2026-12-12: Shorts whose title opens on an everyday problem ("Why does the fitted sheet
    # always pop off?", "Stop buying thin curtains...") got a median 149 views over the last 30
    # Shorts; product-name titles ("Bedsure Pink Cloud Throw...") got 49. 84% of Shorts-feed
    # viewers swipe in the first second, so the opening line has to be the viewer's problem.
    prompt = (
        "Amazon listing title:\n" + item["name"] + "\n\nWrite copy for a 10-second home-decor "
        "product video. Use ONLY facts in the title; no statistics, no prices, no claims about "
        "reviews, no invented features or results. The video must OPEN on the small everyday "
        "problem this product is plainly for (cold couch nights, cluttered counters, a sheet that "
        "won't stay on), never on the product or brand name. Take the problem from a feature the "
        "title STATES (Leakproof -> leaks, Deep Pocket -> sheets popping off) or else from the "
        "plain situation the product is for (a blanket -> a cold couch). Never imply durability, "
        "performance or a result the title does not state. Reply with ONLY JSON:\n"
        '{"head": "2-6 word on-screen opener naming that problem, as a question or a Stop line, '
        'Title Case, no numbers, e.g. Cold Couch Every Night? or Stop Losing Your Lids",'
        ' "short": "plain product name, max 7 words, e.g. Clear 6-Quart Storage Bins",'
        ' "say": "how a narrator names it, max 8 words, words not symbols (no \\"Qt\\", \\"in\\", \\"pk\\")",'
        ' "title": "YouTube Shorts title, max 60 chars, no price, no brand. Opens with the problem as '
        'a question (Why does..., Ever..., Still...) or a Stop line, e.g. Why does the fitted sheet '
        'always pop off the corner?",'
        ' "hook": "first caption line, max 10 words, the same problem in other words, ends with one fitting emoji",'
        ' "tags": ["#tag1", "#tag2", "#tag3"],'
        ' "gain": "2-5 words, the one feature from the title that answers the problem, Title Case, '
        'e.g. Leakproof Flip Lid or Deep 16-Inch Pocket. Choose one a viewer can SEE in a photo of the product (its texture, shape, size, colour, parts) whenever the title states one",'
        ' "action": "one sentence for an AI video model: a gentle, realistic motion of THIS product '
        'gently, no people, no hands, static camera. The product stays upright and in place: it never '
        'flips, tips, falls, opens on its own or moves across the frame. Only soft secondary motion '
        '(steam, light, a fabric ripple, wax melting). Only mechanisms the '
        'title states (a lid lifts OFF unless the title says hinged; no lights, buttons or moving '
        'parts it does not mention). Fabric drapes, settles, ripples; containers fill; covers smooth."}')
    for _try in range(2):
        c = _parse_copy(_claude_text(prompt), item)
        if c:
            return c
    return None


_PROBLEM_OPENER = re.compile(r"^(why|ever|still|stop|tired|sick|no more|how|is|are|does|do|can|"
                             r"your|that|the reason|quit|hate)\b|\?", re.I)


def _parse_copy(out: str, item: dict) -> dict | None:
    m = re.search(r"\{.*\}", out, re.S)
    try:
        c = json.loads(m.group()) if m else None
    except ValueError:
        c = None
    if not c:
        return None
    for k, n in (("head", 40), ("short", 60), ("say", 70), ("title", 70), ("hook", 90), ("gain", 40), ("action", 400)):
        if not isinstance(c.get(k), str) or not c[k].strip() or len(c[k]) > n:
            return None
    if re.search(r"\$|\d+%|\bstars?\b|reviews?", c["head"] + c["gain"] + c["title"] + c["hook"] + c["say"], re.I):
        return None
    brand = (item.get("name") or "").split()[:1]
    for k in ("title", "head"):
        if not _PROBLEM_OPENER.search(c[k]) or (brand and c[k].lower().startswith(brand[0].lower())):
            print(f"  [copy] {k} is not a problem opener: {c[k]!r}")
            return None
    c["tags"] = [t for t in c.get("tags", []) if isinstance(t, str) and re.fullmatch(r"#[a-z0-9]+", t)][:3]
    return c


def entry_for(d: date, item: dict, c: dict, slot: str = "evening") -> dict:
    b = band(item["price"])
    best = item.get("source") in ("bestsellers", "top")
    where = {"Top Home": "Home & Kitchen", "Top Kitchen": "Kitchen"}.get(
        item["category"], item["category"].removeprefix("Top "))
    sub = f"{'Amazon Best-Seller' if best else 'Trending on Amazon'} · {b.title()}"
    fact = (f"{c['short']} is on Amazon's {where} best-seller list right now, {b}." if best
            else f"{c['short']} is climbing Amazon's {where} charts right now, {b}.")
    if item.get("source") == "campaign":   # not on a chart: make no chart claim
        sub = f"{'Gift Pick' if d.strftime('%m-%d') <= '12-24' else 'Amazon Find'} · {b.title()}"
        fact = f"{c['short']}, {b} on Amazon."
    if not SHOW_PRICES:       # no price and no best-seller claim: both can be stale by the day it posts
        sub, fact, best = c["gain"], (f"{c['short']}: {c['gain']}. {b[0].upper() + b[1:]} on Amazon." if SHOW_BANDS and b else
                                      f"{c['short']}: {c['gain']}. Today's price is on Amazon."), False
    tags = " ".join((c["tags"] + ["#amazonfinds", "#amazonhome"])[:5])
    return {"date": d.isoformat(), "slot": slot, "asin": item["asin"], "ref": item["asin"] + "v",
            "gain": c["gain"], "head": c["head"], "sub": sub,
            "name": c["short"], "say": c["say"], "band": b, "title": c["title"],
            "cap": f"{c['hook']}\n\n{fact}{DIS}{tags}", "best": best, "action": c["action"],
            "chart": {"category": item["category"], "rank": item.get("rank"),
                      "source": item.get("source"), "listing": item["name"][:200]},
            "status": "queued"}


def pick(today: date, sched: dict, queue: list, dry: bool) -> list:
    import pinterest_pipeline as pp
    from pinterest_pipeline import product_pin_ai
    made, failed = [], set()      # failed: photo rejected today, do not retry for the next slot
    queued = {(q["date"], q.get("slot", "evening")) for q in queue}
    for d, slot in [(today + timedelta(days=k), s) for k in range(FIRST, LEAD + 1) for s in SLOTS]:
        if slot_key(d.isoformat(), slot) in sched or (d.isoformat(), slot) in queued:
            continue
        # 8 tries (was 4): the photo judge rejects renders that do not match the listing, and
        # the shapes it rejects most (gadgets, lids, handles) are common at the top of the list.
        for item in [i for i in candidates(today, sched, queue)
                     if i["asin"] not in failed and not pp.photo_blocked(i["asin"])][:8]:
            c = write_copy(item)
            if not c:
                print(f"  [pick] {item['asin']}: copy failed validation, next")
                continue
            if dry:
                e = entry_for(d, item, c, slot)
                print(f"  [pick] DRY {d} {slot} {item['asin']} {c['head']} | {c['say']} | {c['action'][:80]}")
                print("        " + e["cap"].replace("\n", " / ")[:300])
                made.append(e)
                queue.append(e)
                break
            photo = REFS / f"{item['asin']}v.jpg"
            if photo.exists():                 # older photos passed a looser check: look again
                listing = pp._fetch_listing_photo(item["asin"])
                good, note = pp._judge_product(photo, item["name"], listing) if listing else (False, "no listing photo")
                if listing:
                    listing.unlink(missing_ok=True)
                print(f"  [pick] {item['asin']} existing photo {'OK' if good else 'reject'}: {note}")
                if not good:
                    failed.add(item["asin"])
                    continue
            else:
                from reel_producer import cf_left
                if cf_left() < 320:            # two tries; leaves tomorrow's pins their share
                    print(f"  [pick] video image share used up ({cf_left()} left), stopping")
                    return made
                ok, note = product_pin_ai(item["name"], item["category"], photo, size=(768, 1344),
                                          allow_dev=False, asin=item["asin"])
                print(f"  [pick] {item['asin']} photo: {note}")
                if not ok or "no listing photo" in note:   # unchecked = could be the wrong product
                    photo.unlink(missing_ok=True)
                    failed.add(item["asin"])
                    continue
            e = entry_for(d, item, c, slot)
            queue.append(e)
            made.append(e)
            print(f"  [pick] {d} {slot} -> {item['asin']} {c['head']!r}")
            break
        else:
            print(f"  [pick] {d} {slot}: no usable product today")
    return made


def clip_ok(clip: Path, photo: Path) -> bool:
    """Look at an action clip before using it. On 2026-12-22 a "board flips over" clip had the
    whole cutting-board set topple onto the counter."""
    from pinterest_pipeline import _claude_text
    strip = clip.with_suffix(".check.jpg")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(clip), "-vf",
                    "fps=1.5,scale=300:-1,tile=6x1", "-frames:v", "1", "-update", "1", str(strip)],
                   capture_output=True, timeout=60)
    out = _claude_text(
        f"Read the image file {strip}: frames of one short product video, left to right in time. Then "
        f"read {photo}: how the product should look. Reply ONLY JSON: {{\"ok\": true/false, "
        "\"note\": \"<10 words>\"}. ok is false if the product falls, tips, flips, floats, melts, "
        "changes shape or colour, multiplies or leaves the frame, if a new object, person or hand "
        "appears, if sparks, scratches, streaks, droplets or specks show up in the air or on the product, "
        "or if anything looks broken or unappealing to a shopper.", tools=True)
    strip.unlink(missing_ok=True)
    m = re.search(r"\{.*\}", out, re.S)
    try:
        v = json.loads(m.group()) if m else {}
    except ValueError:
        v = {}
    print(f"  [action] {'ok' if v.get('ok') is True else 'REJECTED'} {str(v.get('note', 'unchecked'))[:80]}")
    return v.get("ok") is True


def write_vo(e: dict) -> str:
    """One natural spoken line, from the entry's own facts. Empty if it fails the checks."""
    from pinterest_pipeline import _claude_text
    from content_quality_gate import fabrication_match
    prompt = (
        "Write the voiceover for a 7-second product video, 14 to 20 words, the way a friendly person "
        f"talks. Open with this problem in your own words: {e['head']!r}. Then say how this product "
        f"answers it, using only these facts: product = {e['say']}; feature = {e.get('gain')}"
        + (f"; price = {e['band']}{'; it is an Amazon best-seller' if e['best'] else ''}" if SHOW_PRICES else
           ". Never mention price, cost, value or popularity") + ". End with: Link in our "
        "profile. Name the feature; never say what it does for the viewer or that it solves the problem. No other facts or promises, no 'I' or 'we', no exclamation marks, no brand name. "
        "Reply with the voiceover only.")
    for _try in range(3):
        t = _claude_text(prompt).strip().strip('"')
        said = (not re.search(r"\$|dollar|price|cheap|afford|best.?sell|popular", t, re.I)) if not SHOW_PRICES else re.search(r"under (\$?\d+|[a-z-]+ ?[a-z]* dollars)", t, re.I)
        if (11 <= len(t.split()) <= 26 and said and "profile" in t.lower() and not fabrication_match(t)
                and not re.search(r"\d+%|stars?\b|reviews?|guarantee|longer|forever|\balways|never", t, re.I)):
            # 12/29: "a weighted hem that keeps it ... away from your skin" (the listing says only "Weighted Hem")
            v = _claude_text(f"Listing title: {(e.get('chart') or {}).get('listing') or e['say']}\nVoiceover: {t}\nDoes the "
                             "voiceover state any product fact, benefit or result the title does not state? Ignore the opening "
                             "question, the price, best-seller status and 'link in our profile'. Reply ONLY yes or no.").strip().lower()
            if v.startswith("no"):
                return t
    return ""


def vo_script(e: dict) -> str:
    """Problem, the feature that answers it, product + price. Same order as the on-screen beats."""
    head = e["head"].rstrip(".!") + ("" if e["head"].rstrip().endswith("?") else ".")
    gain = f", with {e['gain'].rstrip('.').lower()}" if e.get("gain") else ""
    best = " It's an Amazon best-seller," if e["best"] else ""
    if not SHOW_PRICES:
        return f"{head} Try {e['say']}{gain}. Link in our profile."
    return f"{head} Try {e['say']}{gain}.{best} {e['band']}. Link in our profile."


def beats(e: dict) -> tuple:
    """Second and third on-screen lines: feature, product name, end card."""
    name = "" if set(e["gain"].lower().split()) >= set(e["name"].lower().split()) else e["name"]
    return (e["gain"], name, e["band"].title(), "Link in our profile") if SHOW_PRICES else (
        e["gain"], name, "Like It?", "Tap the link in our profile")


def render(today: date, sched: dict, queue: list, dry: bool) -> list:
    import motion_post
    done = []
    for e in sorted(queue, key=lambda q: (q["date"], q.get("slot", "evening") == "evening")):
        slot, ref = e.get("slot", "evening"), e.get("ref") or e["asin"]
        if e.get("status") != "queued" or slot_key(e["date"], slot) in sched:
            continue
        d = date.fromisoformat(e["date"])
        if d < today or (d == today and FIRST):
            e["status"] = "missed"
            continue
        clips = list((LTX_CLIPS / ref).glob("*.mp4"))
        if len(clips) < 2 and d > today:      # the 07:05 run on the day itself renders regardless
            print(f"  [render] {e['asin']} for {d}: waiting for the Mac's LTX clips")
            continue
        if dry:
            print(f"  [render] DRY {d} {e['asin']} clips={len(clips)}")
            continue
        stem = f"motion-{e['date'].replace('-', '')}-{e['asin']}"
        out = MOTION / f"{stem}.mp4"
        MOTION.mkdir(parents=True, exist_ok=True)
        voice = write_vo(e) or vo_script(e)     # every video since 2026-12-22 (was every other one)
        # The Mac's camera clips were never looked at until 2026-12-24, when one grew a hand and a
        # second lid with garbled lettering. Checked once each; bad ones move to rejected/.
        for c in clips:
            seen = c.with_suffix(".ok")
            if seen.exists():
                continue
            if clip_ok(c, REFS / f"{ref}.jpg"):
                seen.touch()
            else:
                (c.parent / "rejected").mkdir(exist_ok=True)
                c.rename(c.parent / "rejected" / c.name)
        # the product actually doing something (Ian 2026-12-04: "shouldnt just be photo pans"):
        # one Wan 2.2 action clip from the free HF quota, joined to an LTX camera move
        act = LTX_CLIPS / ref / "action" / "wan.mp4"
        if not act.exists() and not act.with_suffix(".rejected").exists() and e.get("action"):
            act.parent.mkdir(parents=True, exist_ok=True)
            if not motion_post.wan_clip(REFS / f"{ref}.jpg", act,
                                        e["action"].rstrip(". ") + "." + motion_post.ACTION_KEEP):
                act.unlink(missing_ok=True)
        if act.exists() and not act.with_suffix(".ok").exists():     # every clip, whoever made it
            if clip_ok(act, REFS / f"{ref}.jpg"):
                act.with_suffix(".ok").touch()
            else:
                act.rename(act.with_suffix(".rejected"))              # kept, and not retried
        meta = MOTION / f"{stem}.json"
        if out.exists() and meta.exists() and json.loads(meta.read_text()).get("layout") == "full":
            used, motion_post.LAST = "full", json.loads(meta.read_text())["motion"]   # done, not scheduled
        else:
            used = motion_post.make(REFS / f"{ref}.jpg", out, e["head"], e["sub"], key=ref,
                                    kind="reel_evening", dur=8.0, kicker="Golden Home picks", voice=voice,
                                    action=act if act.exists() else None,
                                    beats=beats(e)
                                    if e.get("gain") else None)
        info = dict(motion_post.LAST)
        print(f"  [render] {d} {e['asin']} layout={used} {info}")
        if not used:
            continue
        variant = "motion_voice" if info.get("voice") else "motion"
        (MOTION / f"{stem}.json").write_text(json.dumps({
            "format": "motion_showcase", "layout": used, "hook": e["head"],
            "items": [{"asin": e["asin"], "name": e["name"], "band": e["band"].title()}],
            "motion": info, "voiceover": voice if info.get("voice") else "", "chart": e["chart"],
            "approved_by": "Ian in chat 2026-12-04 (automate the products), 2026-12-22 (second video a day)"}, indent=1))
        sched[slot_key(e["date"], slot)] = {
            "date": e["date"], "title": e["title"], "video_file": f"motion/{stem}.mp4",
            "video_dir": "reels", "products": [{"name": e["name"], "price": e["band"] if SHOW_BANDS else "", "asin": e["asin"]}],
            "caption_override": e["cap"], "ig": True, "source": f"social/reels/motion/{stem}.json",
            "variant": variant, "slot": slot}
        e["status"] = "rendered"
        done.append(stem)
        fresh = _load(SCHED, {})
        fresh[slot_key(e["date"], slot)] = sched[slot_key(e["date"], slot)]
        SCHED.write_text(json.dumps(fresh, indent=1, ensure_ascii=False) + "\n")
        QUEUE.write_text(json.dumps(queue, indent=1, ensure_ascii=False) + "\n")
    return done


def commit(msg: str, paths: list[str]) -> None:
    g = ["git", "-C", str(ROOT), "-c", "user.name=GHP Ops", "-c", "user.email=goldenhomeprojectllc@gmail.com"]
    for p in paths:
        if (ROOT / p).exists() or "*" in p:
            subprocess.run(g + ["add", "--", p], capture_output=True)
    if subprocess.run(g + ["diff", "--cached", "--quiet"]).returncode == 0:
        return
    subprocess.run(g + ["commit", "-qm", msg], check=True)
    subprocess.run(g + ["-c", "rebase.autoStash=true", "pull", "--rebase", "-q", "origin", "main"])
    r = subprocess.run(g + ["push", "-q", "origin", "main"], capture_output=True, text=True)
    print("  [git] pushed" if r.returncode == 0 else f"  [git] push failed: {r.stderr[-200:]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--pick-only", action="store_true")
    ap.add_argument("--render-only", action="store_true")
    ap.add_argument("--lead", type=int, default=LEAD)
    ap.add_argument("--today", action="store_true", help="also fill today's open slots")
    a = ap.parse_args()
    globals()["LEAD"] = a.lead
    globals()["FIRST"] = 0 if a.today else 1
    today = date.today()
    subprocess.run(["git", "-C", str(ROOT), "-c", "rebase.autoStash=true", "pull", "--rebase", "-q",
                    "origin", "main"], capture_output=True)
    sched, queue = _load(SCHED, {}), _load(QUEUE, [])
    print(f"== evening_auto {today} (queue {len(queue)})")
    picked = [] if a.render_only else pick(today, sched, queue, a.dry_run)
    rendered = [] if a.pick_only else render(today, sched, queue, a.dry_run)
    if a.dry_run:
        return
    QUEUE.write_text(json.dumps(queue, indent=1, ensure_ascii=False) + "\n")
    # re-read the schedule right before writing: the daily poster's workflow edits it too
    fresh = _load(SCHED, {})
    for k, v in sched.items():
        if k not in fresh:
            fresh[k] = v
    SCHED.write_text(json.dumps(fresh, indent=1, ensure_ascii=False) + "\n")
    paths = ["social/evening_queue.json", "social/reel_v2_schedule.json"]
    paths += [f"social/video_refs/{e['ref']}.jpg" for e in picked]
    paths += [f"social/reels/motion/{s}.mp4" for s in rendered] + [f"social/reels/motion/{s}.json" for s in rendered]
    commit(f"evening: picked {len(picked)}, rendered {len(rendered)} ({today})", paths)


if __name__ == "__main__":
    main()

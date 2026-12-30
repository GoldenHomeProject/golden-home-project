#!/usr/bin/env python3
"""build_video_links.py — "From our videos": every recent video's product, one tap away.

Instagram captions and YouTube Shorts descriptions cannot carry clickable links, so every
caption says "link in bio". The bio led to links.html, which had not changed since
2026-09-15 and held ZERO product links (found 2026-11-03): a viewer who wanted the item from
a video had nowhere to find it. This rebuilds a section at the top of links.html from the
daily poster's logs (each records the video, its hook and its source script with the ASIN),
newest first, and puts a banner on the homepage pointing at it.

Links use the Instagram tracking ID; ?src=yt on the page swaps them to the YouTube one so
Associates still splits revenue by channel.

Run (Pi, cron):  python3 automation/build_video_links.py
"""
from __future__ import annotations

import html
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "automation"))
from pinterest_pipeline import _short_name, _strip_brand  # noqa: E402
import cc_links  # noqa: E402  Creator Connections deeplinks (2026-12-18)

LOGS = ROOT / "automation" / "logs"
LINKS = ROOT / "links.html"
INDEX = ROOT / "index.html"
START, END = "<!-- VIDEO_PICKS_START -->", "<!-- VIDEO_PICKS_END -->"
BSTART, BEND = "<!-- VIDEO_BANNER_START -->", "<!-- VIDEO_BANNER_END -->"
DAYS = 30


def recent_videos() -> list[dict]:
    cut = (datetime.now() - timedelta(days=DAYS)).strftime("%Y-%m-%d")
    out, seen = [], set()
    # Today's videos go up first, from the 08:10 run on. The page was built from the post logs only, so a
    # noon video said "tap the link in our profile" hours before its product was here (2026-12-29).
    today = datetime.now().strftime("%Y-%m-%d")
    try:
        sched = json.loads((ROOT / "social" / "reel_v2_schedule.json").read_text())
    except (OSError, ValueError):
        sched = {}
    for key in (today, f"{today} evening"):
        for it in (sched.get(key) or {}).get("products", [])[:1]:
            if re.fullmatch(r"[A-Z0-9]{10}", it.get("asin") or "") and it["asin"] not in seen:
                seen.add(it["asin"])
                out.append({"date": today, "hook": (sched[key].get("title") or "").strip(), "asin": it["asin"],
                            "name": it.get("name") or "", "yt": None})
    for f in sorted(LOGS.glob("gh_post_*.json"), reverse=True):
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if str(d.get("date", "")) < cut:
            break
        try:
            s = json.loads((ROOT / d.get("source", "")).read_text())
        except (OSError, ValueError):
            continue
        aff = s.get("affiliate_strategy") or {}
        asin = aff.get("amazon_asin")
        name = aff.get("primary_product") or s.get("product_name") or ""
        # Evening motion/Canva reels (social/reels/{motion,canva}/*.json) carry the product
        # as items[0], not affiliate_strategy. Until 2026-12-11 they were skipped, so 8 of
        # 11 evening products since 12/02 were missing here while their voiceover said
        # "the link is on our profile".
        if not asin and isinstance(s.get("items"), list) and s["items"]:
            it = s["items"][0] if isinstance(s["items"][0], dict) else {}
            asin, name = it.get("asin"), it.get("name") or name
        if not asin or asin in seen or not re.fullmatch(r"[A-Z0-9]{10}", asin):
            continue
        seen.add(asin)
        out.append({"date": d["date"], "hook": (d.get("title") or s.get("hook") or "").strip(),
                    "asin": asin, "name": _strip_brand(_short_name(name, limit=70)),
                    "yt": d.get("youtube")})
    # Rotating-format feed posts (generate_format_pins.py) point at this page too.
    try:
        for e in reversed(json.loads((ROOT / "social" / "ig_format_posts.json").read_text())):
            if e.get("date", "") >= cut and e.get("asin") not in seen:
                seen.add(e["asin"])
                out.append({"date": e["date"], "hook": e.get("hook", ""), "asin": e["asin"],
                            "name": e.get("name") or "", "yt": None})
    except (OSError, ValueError):
        pass
    out.sort(key=lambda v: v["date"], reverse=True)
    return out


def deals_box() -> str:
    """Nov 25-30 2026: the link-in-bio page leads with /r/deals (deals_page.py)."""
    d = datetime.now().strftime("%Y-%m-%d")
    from brand import SHOW_PRICES
    if not SHOW_PRICES or not ("2026-11-24" <= d <= "2026-12-01"):
        return ""
    event = "Black Friday" if d < "2026-11-28" else "Cyber Monday"
    return ('<a class="vp-card" href="/r/deals?src=ig" style="border-color:#d4a745;margin-bottom:20px">'
            f'<span class="vp-date">{event}</span>'
            '<span class="vp-hook">Home deals we price-tracked ourselves</span>'
            '<span class="vp-name">Best-sellers below their usual price this week, checked every morning</span>'
            '<span class="vp-btn">See the deals &rarr;</span></a>\n')


THUMBS = ROOT / "images" / "shop"


def thumb(v: dict) -> str:
    """Our own picture of the product (the checked video photo), 4:5, small.
    2026-12-28: this page is where every "link in our profile" lands and it was text only.
    Never an Amazon listing photo: their licence does not allow storing them."""
    out = THUMBS / f"{v['asin']}.webp"
    rel = f"/images/shop/{out.name}"
    try:
        from PIL import Image
        from pinterest_pipeline import photo_blocked
        if photo_blocked(v["asin"]):            # drawn wrong: no picture beats a wrong one
            return ""
        if out.exists():
            return rel
        # Only photos that passed the picker's listing check ("v" files). Frames of old Shorts were
        # text over stock rooms, and 6 of 6 older gadget photos failed the inspector (2026-12-28).
        src = ROOT / "social" / "video_refs" / f"{v['asin']}v.jpg"
        if not src.exists():
            return ""
        im = Image.open(src)
        im = im.convert("RGB")
        w, h = im.size
        if w * 5 > h * 4:
            nw = h * 4 // 5
            im = im.crop(((w - nw) // 2, 0, (w - nw) // 2 + nw, h))
        else:
            nh = w * 5 // 4
            top = int((h - nh) * .55)
            im = im.crop((0, top, w, top + nh))
        THUMBS.mkdir(parents=True, exist_ok=True)
        im.resize((360, 450), Image.LANCZOS).save(out, "WEBP", quality=78)
        return rel
    except Exception as e:  # noqa: BLE001  a missing picture must never stop the page
        print(f"[video-links] no picture for {v['asin']}: {str(e)[:80]}")
        return ""


def bands() -> dict:
    """asin -> 'Under $25' from today's chart scan. Bands only, never an exact price."""
    from brand import SHOW_PRICES
    if not SHOW_PRICES:
        return {}
    try:
        from evening_auto import band
        items = json.loads((ROOT / "social" / "chart_now.json").read_text())["items"]
        return {i["asin"]: b[0].upper() + b[1:] for i in items if (b := band(i.get("price", "")))}
    except Exception:  # noqa: BLE001
        return {}


def section(videos: list[dict]) -> str:
    cards, price = [], bands()
    # A subscription add-on got on here once; nothing without a name can be recognised either.
    videos = [v for v in videos if v["name"] and not re.search(r"auto-renew|subscription", v["name"], re.I)]
    for v in videos:
        v["img"] = thumb(v)
    videos = sorted(videos, key=lambda v: not v["img"])      # stable: newest first within each
    for v in videos:
        day = datetime.strptime(v["date"], "%Y-%m-%d").strftime("%b %-d")
        url = (cc_links.campaign_link(v["asin"]) or
               f"https://www.amazon.com/dp/{v['asin']}?tag=ghpig-20&ascsubtag=links_{v['date'].replace('-', '')}")
        pic = (f'<img src="{v["img"]}" alt="{html.escape(v["name"])}" width="360" height="450" loading="lazy">'
               if v["img"] else "")
        b = price.get(v["asin"], "")
        cards.append(
            f'<a class="vp-card{"" if pic else " vp-text"}" href="{html.escape(url)}" '
            f'rel="sponsored nofollow noopener" target="_blank">{pic}'
            f'<span class="vp-body"><span class="vp-name">{html.escape(v["name"])}</span>'
            + (f'<span class="vp-price">{b}</span>' if b else "") +
            f'<span class="vp-hook">{html.escape(v["hook"])}</span>'
            f'<span class="vp-btn">See it on Amazon</span></span></a>')
    return f"""{START}
<style>
.vp-wrap{{margin:8px 0 28px}}.vp-wrap h2{{font-size:1.15rem;margin:0 0 4px;color:var(--gold,#d4a745)}}
.vp-wrap p.vp-sub{{font-size:.85rem;color:var(--text-secondary,#a8a4a0);margin:0 0 14px}}
.vp-grid{{display:grid;grid-template-columns:1fr 1fr;gap:12px}}
.vp-card{{display:flex;flex-direction:column;text-decoration:none;color:#1d1a16;background:#faf7f2;
 border-radius:14px;overflow:hidden}}
.vp-card img{{display:block;width:100%;height:auto;aspect-ratio:4/5;object-fit:cover;background:#e9e3d8}}
.vp-body{{display:flex;flex-direction:column;flex:1;padding:10px 12px 12px;text-align:left}}
.vp-name{{font-weight:700;font-size:.92rem;line-height:1.25}}
.vp-price{{font-size:.85rem;font-weight:600;color:#8a5a00;margin-top:3px}}
.vp-hook{{font-size:.78rem;line-height:1.35;color:#5d564c;margin:5px 0 10px}}
.vp-btn{{margin-top:auto;display:block;text-align:center;padding:10px 6px;border-radius:9px;
 background:#d4a745;color:#1d1a16;font-size:.85rem;font-weight:700}}
.vp-text{{grid-column:1/-1}}.vp-date{{font-size:.75rem;color:#8a5a00}}
</style>
{deals_box()}<section class="vp-wrap" id="from-videos">
<h2>Shop what you saw</h2>
<p class="vp-sub">Everything from our videos and posts, newest first. Tap to see it on Amazon. Affiliate links:
we may earn a small commission at no extra cost to you.</p>
<div class="vp-grid">{''.join(cards)}</div>
</section>
<script>(function(){{if(new URLSearchParams(location.search).get("src")!=="yt")return;
document.querySelectorAll('#from-videos a[href*="amazon.com/dp/"]').forEach(function(a){{try{{
var u=new URL(a.href);u.searchParams.set("tag","ghpyoutube-20");a.href=u.toString();}}catch(e){{}}}});}})();</script>
{END}"""


def home_block(videos: list[dict], n: int = 8) -> str:
    """The newest pictured products at the top of the homepage. Every video ends on "tap the link in our
    profile" and the Instagram bio opens the homepage, which showed no product at all until 2026-12-30."""
    cards = []
    for v in [v for v in videos if v.get("img")][:n]:
        url = (cc_links.campaign_link(v["asin"]) or
               f"https://www.amazon.com/dp/{v['asin']}?tag=ghpig-20&ascsubtag=home_{v['date'].replace('-', '')}")
        cards.append(f'<a class="hp-card" href="{html.escape(url)}" rel="sponsored nofollow noopener" target="_blank">'
                     f'<img src="{v["img"]}" alt="{html.escape(v["name"])}" width="360" height="450">'
                     f'<span class="hp-body"><span class="hp-name">{html.escape(v["name"])}</span>'
                     '<span class="hp-btn">See it on Amazon</span></span></a>')
    if len(cards) < 4:
        return f"{BSTART}\n{BEND}"
    return f"""{BSTART}
<style>
.hp-wrap{{max-width:1080px;margin:0 auto;padding:92px 16px 8px}}
.hp-wrap h1{{font-size:1.7rem;margin:0 0 6px;color:#f0ece4;text-align:center}}
.hp-wrap p{{font-size:.92rem;color:#b9b3aa;margin:0 0 18px;text-align:center}}
.hp-grid{{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}}
@media(min-width:760px){{.hp-grid{{grid-template-columns:repeat(4,1fr);gap:18px}}}}
.hp-card{{display:flex;flex-direction:column;text-decoration:none;background:#faf7f2;color:#1d1a16;border-radius:14px;overflow:hidden}}
.hp-card img{{display:block;width:100%;height:auto;aspect-ratio:4/5;object-fit:cover;background:#e9e3d8}}
.hp-body{{display:flex;flex-direction:column;flex:1;padding:10px 12px 12px}}
.hp-name{{font-weight:700;font-size:.92rem;line-height:1.25;margin-bottom:10px}}
.hp-btn{{margin-top:auto;text-align:center;padding:10px 6px;border-radius:9px;background:#d4a745;font-size:.85rem;font-weight:700}}
.hp-all{{display:block;text-align:center;margin:18px auto 0;color:#d4a745;font-weight:700;text-decoration:none;padding:10px}}
</style>
<section class="hp-wrap" id="home-picks">
<h1>Shop what you saw</h1>
<p>The products from our newest videos and posts. As an Amazon Associate we earn from qualifying purchases.</p>
<div class="hp-grid">{''.join(cards)}</div>
<a class="hp-all" href="/links.html#from-videos">See everything from our videos &rarr;</a>
</section>
<script>(function(){{if(new URLSearchParams(location.search).get("src")!=="yt")return;
document.querySelectorAll('#home-picks a[href*="amazon.com/dp/"]').forEach(function(a){{try{{
var u=new URL(a.href);u.searchParams.set("tag","ghpyoutube-20");a.href=u.toString();}}catch(e){{}}}});}})();</script>
{BEND}"""


def put(text: str, block: str, start: str, end: str, anchor: str) -> str:
    if start in text:
        return re.sub(re.escape(start) + r".*?" + re.escape(end), lambda _: block, text, flags=re.S)
    i = text.index(anchor) + len(anchor)
    return text[:i] + "\n" + block + "\n" + text[i:]


def main() -> int:
    vids = recent_videos()
    if not vids:
        print("[video-links] no recent videos found — leaving pages alone")
        return 1
    page = LINKS.read_text()
    if START in page:
        page = put(page, section(vids), START, END, "")
    else:   # first run: right under the profile header, above the Storefront button
        cta = "  <!-- Primary CTA: Amazon Storefront -->"
        page = page.replace(cta, section(vids) + "\n\n" + cta, 1)
    LINKS.write_text(page)
    idx = INDEX.read_text()
    INDEX.write_text(put(idx, home_block(vids), BSTART, BEND, "</nav>"))   # after section(): it adds "img"
    print(f"[video-links] {len(vids)} video products on links.html (newest {vids[0]['date']})")

    def _git(*a):
        return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True)
    _git("add", str(LINKS), str(INDEX), *([str(THUMBS)] if THUMBS.exists() else []))
    if _git("diff", "--staged", "--quiet").returncode:
        _git("-c", "user.name=GHP Ops", "-c", "user.email=goldenhomeprojectllc@gmail.com",
             "commit", "-q", "-m", f"links page: {len(vids)} video products")
        _git("-c", "rebase.autoStash=true", "pull", "--rebase", "-q", "origin", "main")
        r = _git("push", "-q", "origin", "main")
        print("[video-links] pushed" if r.returncode == 0 else f"[video-links] push failed {r.stderr[:150]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

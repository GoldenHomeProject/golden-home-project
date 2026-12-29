#!/usr/bin/env python3
"""top_finds.py: one "4 best-sellers" photo grid a day, from EVERYTHING on today's chart.

Why (2026-12-23): the collage job only accepted products that read as one home category AND were
already on that category's hub page, so on 12/22 and 12/23 it built nothing. Ian: promote
anything that sells. This one takes the four products most likely to earn (product_value),
shows a judged photo of each, and links to a small page listing exactly those four, so the
pin's promise and the landing page always match.

Photos: a video photo we already made for the product is reused (free); otherwise one is
rendered and judged against the listing (pinterest_pipeline.product_pin_ai).

    python3 automation/top_finds.py [--dry]      # --dry: render to /tmp/topfinds, queue nothing
"""
from __future__ import annotations

import html
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "automation"))
SOCIAL = ROOT / "social"
PINS = SOCIAL / "pinterest"
QUEUE = SOCIAL / "pinterest_queue.json"
REFS = SOCIAL / "video_refs"
SITE = "https://goldenhomeproject.com"
MAX_PRICE = 35
REPEAT_DAYS = 7
MIN_LEFT = 210         # one product's two tries; this job's share is reel_producer.CF_SHARE

RETAG = ('<script>(function(){var s=new URLSearchParams(location.search).get("src");'
         'var t={yt:"ghpyoutube-20",ig:"ghpig-20",fb:"ghpig-20"}[s];if(!t)return;'
         "document.querySelectorAll('a[href*=\"amazon.com/dp/\"]').forEach(function(a){try{"
         'var u=new URL(a.href);u.searchParams.set("tag",t);a.href=u.toString();}catch(e){}});})();</script>')


def candidates(queue: list[dict]) -> list[dict]:
    import product_value as pv
    from pinterest_pipeline import _blocked_product, photo_blocked
    cut = (datetime.now(timezone.utc) - timedelta(days=REPEAT_DAYS)).isoformat()
    used = {a for p in queue if p.get("format") == "collage" and str(p.get("queued_at", "")) >= cut
            for a in p.get("asins", [])}
    items = json.loads((SOCIAL / "chart_now.json").read_text())["items"]
    ok = [i for i in items if i["asin"] not in used and 0 < pv._num(i.get("price")) <= MAX_PRICE
          and not pv.RESTOCK.search(i["name"]) and not _blocked_product(i["name"]) and not photo_blocked(i["asin"])]
    return pv.ranked(ok)


def photo_for(it: dict, out: Path) -> bool:
    """Square product photo: reuse the video photo, else render one."""
    from PIL import Image
    import pinterest_pipeline as pp
    if out.exists() and time.time() - out.stat().st_mtime < 14 * 86400:
        return True                       # passed the judge for a recent grid
    sq, tall = REFS / f"{it['asin']}.jpg", REFS / f"{it['asin']}v.jpg"
    src = tall if tall.exists() else sq if sq.exists() else None
    if src:                               # older ones passed a looser check: look again
        im = Image.open(src).convert("RGB")
        if src == tall:                   # product sits in the lower half of the tall frame
            im = im.crop((0, im.height - im.width, im.width, im.height))
        im.save(out, "JPEG", quality=94)
        ref = pp._fetch_listing_photo(it["asin"])
        good, note = pp._judge_product(out, it["name"], ref) if ref else (False, "no listing photo")
        if ref:
            ref.unlink(missing_ok=True)
        print(f"    [top] {it['asin']} existing photo {'OK' if good else 'reject'} {note[:160]}")
        if good:
            return True
        out.unlink(missing_ok=True)
    import reel_producer as rp
    if rp.cf_left() < MIN_LEFT:
        print(f"    [top] image allowance low ({rp.cf_left()} left), no new render")
        return False
    good, note = pp.product_pin_ai(it["name"], it.get("category", ""), out, size=(896, 896),
                                   allow_dev=False, asin=it["asin"])
    print(f"    [top] {it['asin']} {'OK' if good else 'reject'} {note[:110]}")
    good = bool(good) and "no listing photo" not in note
    if not good:
        out.unlink(missing_ok=True)       # so a rejected render is never reused
    return good


def pick(cands: list[dict], types: list[str], folder: Path) -> list[dict]:
    """Four products of four different kinds (never two water bottles in one grid)."""
    out, seen = [], set()
    for it, t in zip(cands, types):
        if len(out) == 4:
            break
        key = kind(it["name"])
        if key in seen:
            continue
        p = folder / f"cell-{it['asin']}.jpg"
        if photo_for(it, p):
            seen.add(key)
            out.append(dict(it, photo=p, type=t))
    return out


KINDS = [("drinkware", r"tumbler|bottle|\bcup\b|\bmug\b"), ("candle", r"candle"), ("bedding", r"sheet|duvet|pillow|comforter"),
         ("throw", r"throw|blanket"), ("rug", r"\brug|bath mat"), ("dog", r"\bdogs?\b|puppy"), ("cat", r"\bcats?\b|kitten"),
         ("ball", r"golf|ball")]


def kind(name: str) -> str:
    return next((k for k, rx in KINDS if re.search(rx, name, re.I)), name.lower()[:30])


def page(picks: list[dict], title: str, slug: str) -> str:
    import deals_page as dp
    from brand import price_band
    url = f"{SITE}/r/{slug}"
    desc = f"{title}: " + ", ".join(p["type"] for p in picks) + "."
    head = dp.TEMPLATE.read_text().split("<body>")[0]
    head = re.sub(r'<script type="application/ld\+json">.*?</script>\s*', "", head, flags=re.S)
    head = re.sub(r"<title>.*?</title>", lambda m: f"<title>{html.escape(title)} | Golden Home Project</title>",
                  head, flags=re.S)
    for attr, val in (('name="description"', desc), ('property="og:description"', desc),
                      ('property="og:title"', title), ('property="og:url"', url)):
        head = re.sub(rf'(<meta {attr} content=")[^"]*', lambda m, v=val: m.group(1) + html.escape(v), head)
    head = re.sub(r'(<link rel="canonical" href=")[^"]*', lambda m: m.group(1) + url, head)
    if 'name="robots"' not in head:
        head = head.replace("<head>", '<head>\n  <meta name="robots" content="noindex">', 1)
    cards = []
    for p in picks:
        band = html.escape(price_band(p['price']).lower())     # "" while brand.SHOW_PRICES is off
        facts = f'\n    <div class="product-rating">{band}</div>' if band else ""
        cards.append(f"""  <div class="product-card">
    <div class="product-name">{html.escape(p['type'])}</div>{facts}
    <ul class="value-stack"><li>{html.escape(dp._short(p['name'], 90))}</li></ul>
    <a class="cta" href="https://www.amazon.com/dp/{p['asin']}?tag=ghppinterest-20&amp;ascsubtag={slug.replace('-', '_')}" rel="sponsored nofollow noopener" target="_blank">Check today's price &rarr;</a>
  </div>""")
    return f"""{head}<body>
<div class="wrap">
  <h1>{html.escape(title)}</h1>
  <div class="affiliate-disclosure">As an Amazon Associate, Golden Home Project earns from qualifying purchases. The live listing is the real price.</div>
  <div class="intro"><p>All four were on Amazon's best-seller charts when we made this list. We have not tested them ourselves.</p></div>
{chr(10).join(cards)}
  <a class="back-link" href="/links.html">&larr; More finds from our videos</a>
</div>
{RETAG}
</body>
</html>
"""


def main() -> int:
    dry = "--dry" in sys.argv
    import generate_collage_pins as gc
    import generate_format_pins as gf
    import photo_grid
    from brand import price_band
    import product_value as pv
    day = datetime.now().strftime("%Y-%m-%d")
    slug = f"top-finds-{day}"
    raw = json.loads(QUEUE.read_text())
    queue = raw if isinstance(raw, list) else raw["queue"]
    if not dry and any(p.get("id") == slug for p in queue):
        print("[top] today's grid is already queued")
        return 0
    folder = Path("/tmp/topfinds") if dry else PINS
    folder.mkdir(parents=True, exist_ok=True)
    cands = candidates(queue)[:40]     # 14 until 12/26: reused photos are free, new ones stop at the share
    picks = pick(cands, gc.tile_types([c["name"] for c in cands]), folder)
    if len(picks) < 4:
        print(f"[top] built 0: only {len(picks)} products have a good photo")
        return 0
    band = price_band(str(max(pv._num(p["price"]) for p in picks)))
    title = f"4 Amazon Bestsellers {band}" if band else "4 Popular Amazon Finds"
    cells = [{"photo": p["photo"], "type": p["type"], "band": price_band(p["price"])} for p in picks]
    out = folder / f"{slug}.png"
    photo_grid.render(title, cells, out)
    doc = page(picks, title, slug)
    if dry:
        (folder / f"{slug}.html").write_text(doc)
        photo_grid.render(title, cells, folder / f"{slug}-ig.png", "ig")
        print("[top] dry:", out, [(p["asin"], p["type"]) for p in picks])
        return 0
    (ROOT / "r" / f"{slug}.html").write_text(doc)
    names = ", ".join(p["type"] for p in picks)
    low = min(float(p["rating"]) for p in picks)
    desc = f"{names}. All four were on Amazon's best-seller charts when we made this. Shown as styled renders; check the listing for details."
    queue.append({"id": slug, "asin": picks[0]["asin"], "asins": [p["asin"] for p in picks],
                  "board": "Home Organization Finds", "title": f"{title}: {names}"[:100],
                  "description": (desc + " Tap through for all four. " + gf.DISCLOSURE)[:500],
                  "link": f"{SITE}/r/{slug}", "image_path": str(out.relative_to(ROOT)),
                  "image_url": f"{SITE}/{out.relative_to(ROOT)}",
                  "queued_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                  "posted": False, "source": "top_finds", "format": "collage"})
    QUEUE.write_text(json.dumps(raw, indent=1))
    try:
        gf.queue_ig("collage", slug, dict(title=title, asin=picks[0]["asin"], desc=desc, name=picks[0]["type"]),
                    draw=lambda o: photo_grid.render(title, cells, o, "ig"))
    except Exception as e:  # noqa: BLE001
        print(f"  [top] instagram copy failed: {str(e)[:160]}")

    def git(*a):
        return subprocess.run(["git", "-C", str(ROOT), *a], capture_output=True, text=True)
    git("add", str(QUEUE), str(out), f"r/{slug}.html", str(gf.IG_QUEUE), str(gf.IG_LEDGER),
        *[str(p) for p in (SOCIAL / "instagram").glob(f"{slug}*.jpg")])
    git("-c", "user.name=GHP Ops", "-c", "user.email=goldenhomeprojectllc@gmail.com",
        "commit", "-q", "-m", f"top finds grid {day}")
    git("-c", "rebase.autoStash=true", "pull", "--rebase", "-q", "origin", "main")
    r = git("push", "-q", "origin", "main")
    print("[top] pushed" if r.returncode == 0 else f"[top] push failed: {r.stderr[:200]}")
    print(f"[top] built 1: {title}: {names}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

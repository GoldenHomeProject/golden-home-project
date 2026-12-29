#!/usr/bin/env python3
"""photo_grid.py: "4 finds" pin and Instagram post with a PHOTO of every product.

Ian, 2026-12-22, on a text-only card: "this drab style". The collage, gift-guide and
checklist pins were words on a blank page: 3 checklists averaged 39 views, and no pin of
any format has a save. Each cell here is a product photo that passed the listing-match
judge (pinterest_pipeline.product_pin_ai); a product whose render fails is left out.
"""
from __future__ import annotations

import html
import tempfile
from pathlib import Path

SIZES = {"pin": (1000, 1500), "ig": (1080, 1350)}


def photos(items: list[dict], out_dir: Path, need: int = 4, tries: int = 10) -> list[dict]:
    """The first `need` items whose photo passes, each with a "photo" path."""
    import pinterest_pipeline as pp
    ok = []
    for it in items[:tries]:
        if len(ok) == need:
            break
        p = out_dir / f"cell-{it['asin']}.jpg"
        good, note = pp.product_pin_ai(it["name"], it.get("category", ""), p, size=(896, 896),
                                       allow_dev=False, asin=it["asin"])
        print(f"    [grid] {it['asin']} {'OK' if good else 'reject'} {note[:110]}")
        if good:
            ok.append(dict(it, photo=p))
    return ok


def render(headline: str, cells: list[dict], out: Path, fmt: str = "pin") -> bool:
    """cells: {"photo", "type", "band"}; 4 of them."""
    from playwright.sync_api import sync_playwright
    import studio
    w, h = SIZES[fmt]
    head = 300 if fmt == "pin" else 250
    foot, gap = 74, 14
    e = html.escape
    card = "".join(
        f'<div class="c"><img src="{Path(c["photo"]).resolve().as_uri()}">'
        f'<div class="l"><span class="n">{e(c["type"])}</span>{f"<span class=p>{e(c['band'])}</span>" if c["band"] else ""}</div></div>'
        for c in cells[:4])
    doc = f"""<!doctype html><meta charset="utf-8"><style>{studio._font_face()}
*{{margin:0;padding:0;box-sizing:border-box}}
body{{width:{w}px;height:{h}px;background:#1F3A2E;overflow:hidden;color:#fff}}
.h{{height:{head}px;padding:0 48px;display:flex;align-items:center}}
h1{{font:800 104px/1.0 "Bricolage Grotesque",sans-serif;letter-spacing:-.025em;text-wrap:balance}}
.g{{height:{h - head - foot}px;padding:0 {gap}px;display:grid;grid-template-columns:1fr 1fr;grid-template-rows:1fr 1fr;gap:{gap}px}}
.c{{position:relative;border-radius:20px;overflow:hidden;min-height:0}}
.c img{{width:100%;height:100%;object-fit:cover;display:block}}
.l{{position:absolute;left:0;right:0;bottom:0;padding:90px 20px 20px;background:linear-gradient(transparent,rgba(0,0,0,.78));
  display:flex;flex-direction:column;align-items:flex-start;gap:12px}}
.n{{font:700 34px/1.12 Montserrat,sans-serif}}
.p{{background:#F2B233;color:#1b1406;border-radius:10px;padding:9px 15px;font:800 32px/1 Montserrat,sans-serif}}
.f{{height:{foot}px;display:flex;align-items:center;justify-content:center;font:400 34px/1 "DM Serif Display",serif;color:#F2B233}}
</style><div class="h"><h1>{e(headline)}</h1></div><div class="g">{card}</div><div class="f">Golden Home</div>"""
    with tempfile.TemporaryDirectory() as td, sync_playwright() as pw:
        f = Path(td) / "g.html"
        f.write_text(doc)
        b = pw.chromium.launch(headless=True)
        pg = b.new_page(viewport={"width": w, "height": h})
        pg.goto(f.as_uri(), wait_until="load")
        pg.evaluate("document.fonts.ready")
        pg.evaluate(f"""()=>{{const h=document.querySelector('h1');let s=104;
          while(s>52&&(h.getBoundingClientRect().height>{head - 44}||h.scrollWidth>h.clientWidth+1)){{s-=3;h.style.fontSize=s+'px'}}}}""")
        kw = {"type": "jpeg", "quality": 93} if str(out).endswith(".jpg") else {}
        pg.screenshot(path=str(out), **kw)
        b.close()
    return out.exists()

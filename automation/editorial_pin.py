#!/usr/bin/env python3
"""editorial_pin.py — Canva-quality product pins, laid out in HTML and rendered by Chromium.

Ian, 2026-11-30: "The canva content is high quality. That is how all of our content should
be or better." Canva Free ran out of AI credits after one pin, so the same design is
built here: the product photo full-bleed on top, a gold rule, a cream panel with a serif
headline, one plain line (chart status + price band), the brand, and a faint botanical
line drawing. HTML/CSS gives real typography (kerning, balanced line breaks, auto-fit)
that the PIL layouts in brand_ab.py cannot.

Fonts: DM Serif Display (OFL, bundled in assets/fonts) + Montserrat (system).
  python3 automation/editorial_pin.py photo.jpg out.png "Headline" "Amazon Best-Seller · Under $30" [badge]
"""
from __future__ import annotations

import hashlib
import html
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FONT = ROOT / "assets" / "fonts" / "DMSerifDisplay-Regular.ttf"

# (panel, ink, accent, sub) — picked per product so a board is not one flat colour
PALETTES = (
    ("#F6EFE5", "#2A1C12", "#B8925A", "#3A2C22"),   # cream / espresso / gold (the Canva pin)
    ("#EEF1EA", "#1F2A1E", "#8A9A5B", "#2F3A2C"),   # sage
    ("#F7ECE8", "#2B1A17", "#C08A6E", "#3D2925"),   # blush clay
)

LEAF = """<svg class="leaf" viewBox="0 0 200 200" fill="none" stroke="currentColor" stroke-width="2.2">
<path d="M20 190 C70 140 110 90 150 20"/>
<path d="M45 162 C30 140 32 118 48 104 C58 124 58 146 45 162Z"/>
<path d="M45 162 C70 158 88 146 96 128 C76 128 58 142 45 162Z"/>
<path d="M78 122 C64 100 68 78 84 66 C94 86 92 108 78 122Z"/>
<path d="M78 122 C102 118 120 104 126 86 C106 88 90 102 78 122Z"/>
<path d="M112 76 C102 58 106 40 120 30 C128 48 126 64 112 76Z"/>
<path d="M112 76 C132 72 146 60 150 44 C134 46 120 58 112 76Z"/></svg>"""

PAGE = """<!doctype html><html><head><meta charset="utf-8"><style>
@font-face {{ font-family:"DM Serif Display"; src:url("{font}"); }}
:root {{ --panel:{panel}; --ink:{ink}; --gold:{accent}; --sub:{sub}; }}
* {{ margin:0; padding:0; box-sizing:border-box; }}
html,body {{ width:1000px; height:1500px; background:var(--panel); overflow:hidden; }}
.photo {{ position:absolute; inset:0 0 auto 0; height:1030px; overflow:hidden; }}
.photo img {{ width:100%; height:100%; object-fit:cover; object-position:center 55%; }}
.badge {{ position:absolute; top:44px; left:44px; background:rgba(255,255,255,.93); color:var(--ink);
  font:600 26px/1 Montserrat,sans-serif; letter-spacing:.14em; text-transform:uppercase;
  padding:16px 24px; border-radius:40px; box-shadow:0 6px 24px rgba(0,0,0,.12); }}
.rule {{ position:absolute; top:1030px; left:0; right:0; height:4px; background:var(--gold); }}
.panel {{ position:absolute; top:1034px; left:0; right:0; bottom:0; display:flex; flex-direction:column;
  align-items:center; justify-content:center; padding:0 70px 16px; }}
.leaf {{ position:absolute; left:-10px; bottom:-10px; width:250px; opacity:.2; color:var(--gold); }}
h1 {{ font:400 84px/1.06 "DM Serif Display",serif; color:var(--ink); text-align:center; text-wrap:balance; }}
.sub {{ margin-top:24px; font:500 32px/1.25 Montserrat,sans-serif; color:var(--sub); text-align:center; }}
.txt {{ display:flex; flex-direction:column; align-items:center; position:relative; }}
.brand {{ margin-top:32px; font:400 36px/1 "DM Serif Display",serif; color:var(--gold); }}
</style></head><body>
<div class="photo"><img src="{photo}"></div>
{badge}<div class="rule"></div>
<div class="panel">{leaf}<div class="txt" id="t"><h1 id="h">{headline}</h1><div class="sub">{subline}</div>
<div class="brand">Golden Home</div></div></div>
<script>
// shrink the headline until the panel fits (3-line headlines, long words)
const h = document.getElementById('h'), t = document.getElementById('t'), p = document.querySelector('.panel');
document.fonts.load('84px "DM Serif Display"').then(() => document.fonts.ready).then(() => {{
  let s = 84; while (t.offsetHeight > p.clientHeight - 56 && s > 46) {{ s -= 2; h.style.fontSize = s + 'px'; }}
  document.body.dataset.ready = s;
}});
</script></body></html>"""


def render(photo: Path, out: Path, headline: str, subline: str, badge: str = "",
           key: str = "") -> bool:
    """Write a 1000x1500 PNG. Returns False (never raises) so a caller can fall back."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  [editorial] playwright missing")
        return False
    if not FONT.exists():
        print(f"  [editorial] font missing: {FONT}")
        return False
    idx = int(hashlib.md5((key or headline).encode()).hexdigest(), 16) % len(PALETTES)
    panel, ink, accent, sub = PALETTES[idx]
    doc = PAGE.format(
        font=FONT.resolve().as_uri(), panel=panel, ink=ink, accent=accent, sub=sub,
        photo=Path(photo).resolve().as_uri(), leaf=LEAF,
        badge=f'<div class="badge">{html.escape(badge)}</div>' if badge else "",
        headline=html.escape(headline), subline=html.escape(subline))
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as f:
            f.write(doc)
            page_path = Path(f.name)
        with sync_playwright() as pw:
            b = pw.chromium.launch(headless=True)
            pg = b.new_page(viewport={"width": 1000, "height": 1500}, device_scale_factor=1)
            pg.goto(page_path.as_uri(), wait_until="load", timeout=30000)
            pg.wait_for_function("document.body.dataset.ready", timeout=10000)
            pg.evaluate("document.fonts.ready")
            pg.screenshot(path=str(out), clip={"x": 0, "y": 0, "width": 1000, "height": 1500})
            b.close()
        page_path.unlink(missing_ok=True)
        return out.exists() and out.stat().st_size > 50_000
    except Exception as e:  # noqa: BLE001
        print(f"  [editorial] render failed: {str(e)[:160]}")
        return False


if __name__ == "__main__":
    a = sys.argv[1:]
    ok = render(Path(a[0]), Path(a[1]), a[2], a[3], a[4] if len(a) > 4 else "")
    print("ok" if ok else "failed")
    raise SystemExit(0 if ok else 1)

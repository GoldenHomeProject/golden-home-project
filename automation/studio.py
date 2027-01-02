#!/usr/bin/env python3
"""studio.py — a rotating set of designed layouts (stills AND short motion clips).

Ian, 2026-12-02: "it doesnt always have to be the same, mix it up, give variety and high
quality content ... you are able to create images and videos too so use that as well".
editorial_pin.py gave every post one look. This adds four more looks, each laid out in
HTML/CSS (real typography) and rendered by headless Chromium, and a motion mode that
plays the same layout as a 6-8 s animated clip (frame-by-frame, so it is deterministic and
sharp, then ffmpeg -> H.264).

Layouts
  editorial  photo on top, cream panel, serif headline           (editorial_pin.py)
  magazine   full-bleed photo, dark fade, big white headline, kicker
  arch       cream page, the photo in an arched frame, headline under it
  spotlight  the product CUT OUT (rembg) on a soft colour field, big type around it
  poster     framed photo on a bold colour block, handwritten note, stacked type
  trio       three products in arches: "3 trending finds"           (needs 3 photos)

Every layout takes the same words (headline, subline, kicker), so the facts gate that
writes them is unchanged. Prices stay as bands (the caller passes "Under $40").

  python3 automation/studio.py photo.jpg out.png "Headline" "Trending on Amazon · Under $40" --layout arch --fmt ig
  python3 automation/studio.py photo.jpg out.mp4 "Headline" "Sub" --layout magazine --fmt story --motion
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import random
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FONTS = ROOT / "assets" / "fonts"
HISTORY = Path.home() / ".ghp-engagement" / "studio_history.json"
STUDIO_PY = Path.home() / ".ghp-studio" / "venv" / "bin" / "python"   # has rembg

FORMATS = {"pin": (1000, 1500), "ig": (1080, 1350), "story": (1080, 1920), "square": (1080, 1080)}
# Reels/Shorts cover the bottom ~15% (buttons, caption) and the top ~8% (header)
SAFE = {"pin": (60, 60), "ig": (60, 60), "story": (170, 330), "square": (60, 60)}

# (bg, ink, accent, soft) — warm, editorial, never neon
PALETTES = {
    "cream":  ("#F6EFE5", "#2A1C12", "#B8925A", "#E9DCC8"),
    "sage":   ("#E8EDE3", "#1F2A1E", "#7F8F55", "#D3DCCB"),
    "blush":  ("#F6E8E3", "#2B1A17", "#C0846A", "#EBD3CB"),
    "sky":    ("#E6EDF2", "#18242E", "#5D7C93", "#CFDCE6"),
    "butter": ("#F7F0D9", "#2A2412", "#B5933A", "#EDE2BC"),
    "clay":   ("#EAD9CB", "#2E1D14", "#9E5E3E", "#DCC3B0"),
    "ink":    ("#1E1B18", "#F6EFE5", "#D2AE72", "#2E2A26"),
}

STILL_LAYOUTS = ("editorial", "magazine", "arch", "spotlight", "poster")
# No "spotlight": it shows a still cut-out of the product, so a video never plays in it
# (caught 2026-12-03 on the 12/5 evening reel). Spotlight stays for stills / end cards.
# No "magazine" either while every motion source is SQUARE (LTX 512², Wan 640², parallax):
# full-bleed 9:16 crops ~45% of the width and cut the product off on both sides.
MOTION_LAYOUTS = ("arch", "poster")


def _font_face() -> str:
    f = {"DM Serif Display": "DMSerifDisplay-Regular.ttf", "Playfair": "PlayfairDisplay.ttf",
         "PlayfairItalic": "PlayfairDisplay-Italic.ttf", "Caveat": "Caveat.ttf"}
    return "\n".join(f'@font-face{{font-family:"{k}";src:url("{(FONTS / v).resolve().as_uri()}");'
                     f'font-weight:100 900;}}' for k, v in f.items() if (FONTS / v).exists())


# ---------------------------------------------------------------- photo helpers
def dominant(photo: Path) -> tuple[int, int, int]:
    from PIL import Image
    with Image.open(photo) as im:
        sm = im.convert("RGB").resize((64, 64))
        w, h = sm.size
        c = sm.crop((w // 4, h // 4, 3 * w // 4, 3 * h // 4)).quantize(4).convert("RGB")
        cols = sorted(c.getcolors(4096), reverse=True)
    return cols[0][1]


def pick_palette(photo: Path, key: str, exclude: tuple[str, ...] = ("ink",)) -> str:
    """A palette that sits well with the product: not the same hue (it would vanish), and
    varied across posts (seeded by key)."""
    r, g, b = dominant(photo)
    names = [n for n in PALETTES if n not in exclude]

    def dist(n):
        hx = PALETTES[n][0].lstrip("#")
        pr, pg, pb = (int(hx[i:i + 2], 16) for i in (0, 2, 4))
        return (pr - r) ** 2 + (pg - g) ** 2 + (pb - b) ** 2
    far = sorted(names, key=dist, reverse=True)[:4]   # contrast with the product
    return random.Random(key).choice(far)


def cutout(photo: Path, out: Path) -> bool:
    """Product cut-out (transparent PNG) with rembg, in its own venv. Refuses masks that
    are clearly wrong: almost nothing kept, or nearly the whole frame (background kept)."""
    if not STUDIO_PY.exists():
        return False
    code = ("import sys;from rembg import remove,new_session;from PIL import Image;"
            "im=Image.open(sys.argv[1]).convert('RGB');"
            "o=remove(im,session=new_session('isnet-general-use'),post_process_mask=True);"
            "a=o.getchannel('A');fr=sum(1 for p in a.getdata() if p>128)/(a.width*a.height);"
            "bb=a.point(lambda p:255 if p>128 else 0).getbbox();"
            "m=max(2,a.width//100);"
            "edge=bool(bb) and (bb[0]<=m or bb[1]<=m or bb[2]>=a.width-m or bb[3]>=a.height-m);"
            "o.crop(bb).save(sys.argv[2]) if bb else None;print(int(edge),round(fr,3))")
    try:
        r = subprocess.run([str(STUDIO_PY), "-c", code, str(photo), str(out)],
                           capture_output=True, text=True, timeout=240)
        edge, frac = (float(x) for x in (r.stdout.strip().splitlines() or ["0 0"])[-1].split())
    except Exception as e:  # noqa: BLE001
        print(f"  [studio] cutout failed: {str(e)[:120]}")
        return False
    # Runs off the photo's edge: the cut-out ends in a straight chop (a bed, 12/27).
    ok = 0.06 <= frac <= 0.6 and not edge and out.exists()
    print(f"  [studio] cutout kept {frac:.0%} of the frame{', runs off the edge' if edge else ''} -> {'ok' if ok else 'rejected'}")
    return ok


# ---------------------------------------------------------------- layouts (HTML)
BASE_CSS = """
*{margin:0;padding:0;box-sizing:border-box}
html,body{width:1000px;height:%(lh)dpx;overflow:hidden;background:var(--bg)}
:root{--bg:%(bg)s;--ink:%(ink)s;--gold:%(accent)s;--soft:%(soft)s}
.brand{font:400 34px/1 "DM Serif Display",serif;color:var(--gold);letter-spacing:.01em}
.kick{font:600 22px/1 Montserrat,sans-serif;letter-spacing:.22em;text-transform:uppercase}
.sub{font:500 30px/1.3 Montserrat,sans-serif}
h1{font-family:"DM Serif Display",serif;font-weight:400;text-wrap:balance}
video{width:100%%;height:100%%;object-fit:cover;display:block}
@keyframes up{from{opacity:0;transform:translateY(60px)}to{opacity:1;transform:none}}
@keyframes fade{from{opacity:0}to{opacity:1}}
@keyframes zoom{from{transform:scale(1.0)}to{transform:scale(1.09)}}
@keyframes pop{0%%{opacity:0;transform:translateY(80px) scale(.86)}70%%{opacity:1;transform:translateY(-6px) scale(1.01)}100%%{opacity:1;transform:none}}
@keyframes grow{from{transform:scaleX(0)}to{transform:scaleX(1)}}
@keyframes float{0%%,100%%{transform:translateY(0)}50%%{transform:translateY(-14px)}}
.m .a-up{animation:up .9s cubic-bezier(.2,.7,.2,1) both}
.m .a-fade{animation:fade 1s ease both}
.m .a-pop{animation:pop 1.1s cubic-bezier(.2,.7,.2,1) both}
.m .a-grow{animation:grow .9s cubic-bezier(.6,0,.2,1) both;transform-origin:left}
.m .a-zoom{animation:zoom var(--dur) linear both}
"""


def _magazine(c):
    top, bot = c["safe"]
    return f"""
<style>
.ph{{position:absolute;inset:0;overflow:hidden}} .ph img{{width:100%;height:100%;object-fit:cover}}
.fade{{position:absolute;inset:0;background:linear-gradient(180deg,rgba(0,0,0,.28) 0%,rgba(0,0,0,0) 22%,rgba(0,0,0,0) 42%,rgba(12,9,6,.82) 78%,rgba(12,9,6,.9) 100%)}}
.top{{position:absolute;top:{top}px;left:64px;right:64px;display:flex;align-items:center;gap:18px;color:#fff}}
.top .bar{{width:56px;height:3px;background:var(--gold)}}
.txt{{position:absolute;left:64px;right:64px;bottom:{bot}px;color:#fff}}
h1{{font-size:96px;line-height:1.02;color:#fff}}
.sub{{margin-top:26px;color:rgba(255,255,255,.88)}}
.rule{{width:120px;height:3px;background:var(--gold);margin:30px 0 24px}}
.txt .brand{{color:var(--gold)}}
</style>
<div class="ph"><img class="a-zoom" src="{c['photo']}"></div><div class="fade"></div>
<div class="top a-fade" style="animation-delay:.2s"><div class="bar"></div><div class="kick">{c['kicker']}</div></div>
<div class="txt"><h1 id="h" class="a-up" style="animation-delay:.5s">{c['headline']}</h1>
<div class="sub a-up" style="animation-delay:1.1s">{c['subline']}</div>
<div class="rule a-grow" style="animation-delay:1.5s"></div><div class="brand a-fade" style="animation-delay:1.8s">Golden Home</div></div>"""


def _arch(c):
    top, bot = c["safe"]
    lh = c["lh"]
    ah = min(int(lh * .56), 880)
    aw = min(int(ah * .74), 760)
    return f"""
<style>
.kick{{position:absolute;top:{top}px;left:0;right:0;text-align:center;color:var(--gold)}}
.frame{{position:absolute;top:{top + 56}px;left:{(1000 - aw) // 2}px;width:{aw}px;height:{ah}px;
  border-radius:{aw // 2}px {aw // 2}px 18px 18px;overflow:hidden;box-shadow:0 30px 60px rgba(40,25,10,.18)}}
.frame img{{width:100%;height:100%;object-fit:cover}}
.line{{position:absolute;top:{top + 40}px;left:{(1000 - aw) // 2 - 22}px;width:{aw + 44}px;height:{ah + 32}px;
  border:2px solid var(--gold);border-radius:{aw // 2 + 22}px {aw // 2 + 22}px 26px 26px;opacity:.55}}
.txt{{position:absolute;top:{top + 56 + ah + 50}px;bottom:{bot}px;left:70px;right:70px;display:flex;
  flex-direction:column;align-items:center;justify-content:center;text-align:center;color:var(--ink)}}
h1{{font-size:80px;line-height:1.05;color:var(--ink)}}
.sub{{margin-top:22px;color:var(--ink);opacity:.8}}
.brand{{margin-top:26px}}
</style>
<div class="kick a-fade">{c['kicker']}</div><div class="line a-fade" style="animation-delay:.3s"></div>
<div class="frame a-pop"><img class="a-zoom" src="{c['photo']}"></div>
<div class="txt bound"><h1 id="h" class="a-up" style="animation-delay:.8s">{c['headline']}</h1>
<div class="sub a-up" style="animation-delay:1.3s">{c['subline']}</div><div class="brand a-fade" style="animation-delay:1.7s">Golden Home</div></div>"""


def _spotlight(c):
    top, bot = c["safe"]
    lh = c["lh"]
    return f"""
<style>
body{{background:radial-gradient(ellipse 70% 55% at 50% 52%,#fff 0%,var(--bg) 62%,var(--soft) 100%)}}
.kick{{position:absolute;top:{top}px;left:0;right:0;text-align:center;color:var(--gold)}}
h1{{position:absolute;top:{top + 50}px;left:60px;right:60px;text-align:center;font-size:92px;line-height:1.02;color:var(--ink)}}
.prod{{position:absolute;left:0;right:0;top:{top + 290}px;bottom:{bot + 175}px;display:flex;justify-content:center;align-items:flex-end}}
.prod img{{max-height:100%;max-width:84%;object-fit:contain;filter:drop-shadow(0 34px 28px rgba(40,25,10,.28))}}
.shadow{{position:absolute;left:28%;right:28%;bottom:{bot + 158}px;height:36px;border-radius:50%;
  background:radial-gradient(closest-side,rgba(40,25,10,.25),rgba(40,25,10,0))}}
.foot{{position:absolute;left:60px;right:60px;bottom:{bot}px;text-align:center;color:var(--ink)}}
.chip{{display:inline-block;background:var(--ink);color:var(--bg);font:600 26px/1 Montserrat,sans-serif;
  letter-spacing:.08em;padding:18px 30px;border-radius:40px}}
.brand{{margin-top:24px}}
.m .flo{{animation:float 3.2s ease-in-out 1.2s infinite}}
</style>
<div class="kick a-fade">{c['kicker']}</div>
<h1 id="h" class="a-up" style="animation-delay:.2s">{c['headline']}</h1>
<div class="shadow a-fade" style="animation-delay:.8s"></div>
<div class="prod a-pop" style="animation-delay:.5s"><img class="flo" src="{c['cut']}"></div>
<div class="foot"><div class="chip a-up" style="animation-delay:1.2s">{c['subline']}</div>
<div class="brand a-fade" style="animation-delay:1.6s">Golden Home</div></div>"""


def _poster(c):
    top, bot = c["safe"]
    lh = c["lh"]
    fh = int(lh * .46)
    return f"""
<style>
body{{background:var(--soft)}}
.block{{position:absolute;left:0;right:0;top:0;height:{int(lh * .44)}px;background:var(--bg)}}
.kick{{position:absolute;top:{top}px;left:70px;color:var(--gold)}}
h1{{position:absolute;top:{top + 46}px;left:70px;right:70px;font-size:88px;line-height:1.0;color:var(--ink);text-align:left}}
.pic{{position:absolute;left:110px;right:110px;top:{int(lh * .44 - fh * .32)}px;height:{fh}px;background:#fff;padding:18px 18px 18px;
  box-shadow:0 26px 50px rgba(30,20,10,.22);transform:rotate(-2.2deg)}}
.pic img{{width:100%;height:100%;object-fit:cover}}
.note{{position:absolute;right:90px;top:{int(lh * .44 + fh * .7)}px;font:600 58px/1 Caveat,cursive;color:var(--gold);transform:rotate(-4deg)}}
.foot{{position:absolute;left:70px;right:70px;bottom:{bot}px;display:flex;justify-content:space-between;align-items:flex-end;color:var(--ink)}}
.sub{{max-width:70%;font-weight:600}}
</style>
<div class="block"></div><div class="kick a-fade">{c['kicker']}</div>
<h1 id="h" class="a-up" style="animation-delay:.2s">{c['headline']}</h1>
<div class="pic a-pop" style="animation-delay:.6s"><img class="a-zoom" src="{c['photo']}"></div>
<div class="note a-fade" style="animation-delay:1.5s">{c['note']}</div>
<div class="foot"><div class="sub a-up" style="animation-delay:1.2s">{c['subline']}</div><div class="brand a-fade" style="animation-delay:1.7s">Golden Home</div></div>"""


def _trio(c):
    top, bot = c["safe"]
    lh = c["lh"]
    cards = "".join(
        f'<div class="card a-pop" style="animation-delay:{.4 + i * .25:.2f}s"><div class="ar"><img src="{p}"></div>'
        f'<div class="n">{i + 1}</div><div class="nm">{html.escape(n)}</div></div>'
        for i, (p, n) in enumerate(zip(c["photos"], c["names"])))
    return f"""
<style>
.kick{{position:absolute;top:{top}px;left:0;right:0;text-align:center;color:var(--gold)}}
h1{{position:absolute;top:{top + 46}px;left:60px;right:60px;text-align:center;font-size:84px;line-height:1.02;color:var(--ink)}}
.row{{position:absolute;left:40px;right:40px;top:{int(lh * .36)}px;display:flex;gap:26px}}
.card{{flex:1;text-align:center}} .ar{{height:{int(lh * .36)}px;border-radius:150px 150px 14px 14px;overflow:hidden;box-shadow:0 18px 36px rgba(40,25,10,.16)}}
.ar img{{width:100%;height:100%;object-fit:cover}}
.n{{margin:-34px auto 0;width:64px;height:64px;border-radius:50%;background:var(--gold);color:#fff;position:relative;
  font:400 38px/64px "DM Serif Display",serif}}
.nm{{margin-top:14px;font:600 24px/1.25 Montserrat,sans-serif;color:var(--ink)}}
.foot{{position:absolute;left:60px;right:60px;bottom:{bot}px;text-align:center;color:var(--ink)}}
.brand{{margin-top:18px}}
</style>
<div class="kick a-fade">{c['kicker']}</div><h1 id="h" class="a-up" style="animation-delay:.1s">{c['headline']}</h1>
<div class="row">{cards}</div>
<div class="foot"><div class="sub a-up" style="animation-delay:1.3s">{c['subline']}</div><div class="brand a-fade" style="animation-delay:1.6s">Golden Home</div></div>"""


BUILDERS = {"magazine": _magazine, "arch": _arch, "spotlight": _spotlight, "poster": _poster, "trio": _trio}
HEAD_MAX = {"magazine": 96, "arch": 80, "spotlight": 92, "poster": 88, "trio": 84}
NOTES = ("trending now", "worth a look", "on our list")   # "gift idea?" ran on a yoga block in January


def _page(layout: str, c: dict, motion: bool, dur: float) -> str:
    bg, ink, accent, soft = PALETTES[c["palette"]]
    css = BASE_CSS % {"lh": c["lh"], "bg": bg, "ink": ink, "accent": accent, "soft": soft}
    body = BUILDERS[layout](c)
    if c.get("video"):
        # motion photo: the product clip plays where the photo would sit (same crop/zoom)
        body = body.replace('<img class="a-zoom" src="%s">' % c["photo"],
                            '<video class="a-zoom" src="%s" muted playsinline preload="auto"></video>' % c["video"])
    mx = HEAD_MAX[layout]
    # Auto-fit: shrink the headline until nothing overlaps the block below it / overflows.
    fit = f"""
<script>
const h=document.getElementById('h');
function bad(){{
  const r=h.getBoundingClientRect();
  if(r.height>{int(c['lh'] * .36)} || r.top<0 || r.bottom>{c['lh']}) return true;
  for(const el of document.querySelectorAll('.prod,.pic,.row')){{        // blocks UNDER the headline
    if(r.bottom>el.getBoundingClientRect().top-18) return true;}}
  const t=document.querySelector('.txt.bound');                                 // bounded text panels
  return !!(t && t.scrollHeight>t.clientHeight+2);
}}
document.fonts.load('{mx}px "DM Serif Display"').then(()=>document.fonts.ready).then(()=>Promise.all(
  [...document.querySelectorAll('video')].map(v=>v.readyState>=2?1:new Promise(r=>v.addEventListener('loadeddata',r,{{once:true}})))
)).then(()=>{{
  document.getAnimations().forEach(a=>{{a.pause();a.currentTime=60000}});
  let s={mx}; while(bad() && s>44){{s-=2;h.style.fontSize=s+'px'}}
  document.getAnimations().forEach(a=>a.currentTime=0);
  document.body.dataset.ready=s;
}});
</script>"""
    cls = "m" if motion else ""
    return (f'<!doctype html><html><head><meta charset="utf-8"><style>{_font_face()}</style>'
            f'<style>:root{{--dur:{dur}s}}</style><style>{css}</style></head>'
            f'<body class="{cls}">{body}{fit}</body></html>')


# ---------------------------------------------------------------- rendering
def _ctx(photo, headline, subline, kicker, key, fmt, layout, photos=None, names=None, cut=None, video=None):
    w, h = FORMATS[fmt]
    lh = round(1000 * h / w)
    top, bot = SAFE[fmt]
    pal = pick_palette(photo, key + layout)
    if layout == "magazine":
        pal = "ink"
    return {"photo": Path(photo).resolve().as_uri(), "headline": html.escape(headline),
            "subline": html.escape(subline), "kicker": html.escape(kicker or kicker_for(key)),
            "lh": lh, "fmt": fmt, "safe": (top, bot), "palette": pal,
            "note": random.Random(key).choice(NOTES),
            "cut": Path(cut).resolve().as_uri() if cut else "",
            "photos": [Path(p).resolve().as_uri() for p in (photos or [])], "names": names or [],
            "video": Path(video).resolve().as_uri() if video else ""}


def _open(pw, doc: str, fmt: str):
    w, h = FORMATS[fmt]
    lh = round(1000 * h / w)
    tmp = Path(tempfile.mkstemp(suffix=".html")[1])
    tmp.write_text(doc)
    b = pw.chromium.launch(headless=True)
    pg = b.new_page(viewport={"width": 1000, "height": lh}, device_scale_factor=w / 1000)
    pg.goto(tmp.as_uri(), wait_until="load", timeout=30000)
    pg.wait_for_function("document.body.dataset.ready", timeout=15000)
    return b, pg, lh, tmp


def render(photo: Path, out: Path, headline: str, subline: str, *, layout: str, fmt: str = "pin",
           kicker: str = "", key: str = "", motion: bool = False, dur: float = 7.0,
           photos: list | None = None, names: list | None = None, video: Path | None = None) -> bool:
    """Still PNG/JPG, or with motion=True an MP4 (H.264, 30 fps, silent). Never raises.
    video: a WebM clip (VP9, all-intra so seeks are exact) shown in place of the photo."""
    try:
        from playwright.sync_api import sync_playwright
        if layout == "editorial":
            if video:
                return False
            import editorial_pin
            return editorial_pin.render(Path(photo), Path(out), headline, subline, key=key, fmt=fmt)
        cut = None
        if layout == "spotlight":
            cut = Path(tempfile.mkstemp(suffix=".png")[1])
            if not cutout(Path(photo), cut):
                return False
        c = _ctx(photo, headline, subline, kicker, key or headline, fmt, layout, photos, names, cut, video)
        doc = _page(layout, c, motion, dur)
        with sync_playwright() as pw:
            b, pg, lh, tmp = _open(pw, doc, fmt)
            if not motion:
                pg.evaluate("document.getAnimations().forEach(a=>{a.pause();a.currentTime=60000})")
                pg.screenshot(path=str(out), clip={"x": 0, "y": 0, "width": 1000, "height": lh},
                              **({"type": "jpeg", "quality": 94} if str(out).endswith(".jpg") else {}))
            else:
                _record(pg, lh, Path(out), dur)
            b.close()
        tmp.unlink(missing_ok=True)
        if cut:
            cut.unlink(missing_ok=True)
        return Path(out).exists() and Path(out).stat().st_size > 40_000
    except Exception as e:  # noqa: BLE001
        print(f"  [studio] {layout}/{fmt} failed: {str(e)[:200]}")
        return False


_SEEK = """async (t) => { for (const v of document.querySelectorAll('video')) {
  const tt = Math.max(0, Math.min(t, v.duration - 0.04));
  if (Math.abs(v.currentTime - tt) < 0.004) continue;
  await new Promise(r => { v.addEventListener('seeked', r, {once: true}); v.currentTime = tt; }); } }"""


def _record(pg, lh: int, out: Path, dur: float, fps: int = 30) -> None:
    """Step every CSS animation to t and screenshot: frame-exact, no dropped frames."""
    ff = shutil.which("ffmpeg")
    w = pg.viewport_size["width"]
    proc = subprocess.Popen(
        [ff, "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(fps), "-c:v", "mjpeg",
         "-i", "-", "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-pix_fmt", "yuv420p",
         "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-movflags", "+faststart", str(out)],
        stdin=subprocess.PIPE)
    pg.evaluate("document.getAnimations().forEach(a=>a.pause())")
    for i in range(int(dur * fps)):
        t = i * 1000 / fps
        pg.evaluate(f"document.getAnimations().forEach(a=>a.currentTime={t})")
        pg.evaluate(_SEEK, t / 1000)
        proc.stdin.write(pg.screenshot(type="jpeg", quality=92,
                                       clip={"x": 0, "y": 0, "width": w, "height": lh}))
    proc.stdin.close()
    proc.wait(timeout=300)


# ---------------------------------------------------------------- variety
KICKERS = ("Today's find", "Golden Home picks", "Worth a look", "The edit", "Found on Amazon")


def kicker_for(key: str) -> str:
    return random.Random(key).choice(KICKERS)


def choose(kind: str, key: str, options: tuple[str, ...] = STILL_LAYOUTS) -> list[str]:
    """Layouts to try, in order: the least-recently-used first, so consecutive posts
    on a channel never share a look. `kind` = channel/slot ("pin", "ig", "reel_card")."""
    hist = {}
    try:
        hist = json.loads(HISTORY.read_text())
    except (OSError, ValueError):
        pass
    used = hist.get(kind, [])
    rnd = random.Random(f"{key}{datetime.now():%F}")
    order = sorted(options, key=lambda L: (used[::-1].index(L) * -1 if L in used else -999, rnd.random()))
    return order


def remember(kind: str, layout: str) -> None:
    try:
        hist = json.loads(HISTORY.read_text()) if HISTORY.exists() else {}
    except (OSError, ValueError):
        hist = {}
    hist[kind] = (hist.get(kind, []) + [layout])[-12:]
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    HISTORY.write_text(json.dumps(hist))


def render_varied(kind: str, photo: Path, out: Path, headline: str, subline: str, *, fmt: str,
                  kicker: str = "", key: str = "", motion: bool = False, dur: float = 7.0,
                  options: tuple[str, ...] | None = None, video: Path | None = None, check=None) -> str | None:
    """Render with the next layout in the rotation; falls through layouts on failure.
    check(finished image) -> (ok, why): a design it refuses falls through too.
    Returns the layout used, or None."""
    opts = options or (MOTION_LAYOUTS if motion else STILL_LAYOUTS)
    for layout in choose(kind, key, opts):
        if render(photo, out, headline, subline, layout=layout, fmt=fmt, kicker=kicker, key=key,
                  motion=motion, dur=dur, video=video):
            ok, why = check(Path(out)) if check else (True, "")
            if not ok:
                print(f"  [studio] {kind}: {layout} refused: {why}")
                Path(out).unlink(missing_ok=True)
                continue
            remember(kind, layout)
            print(f"  [studio] {kind}: {layout} ({fmt}{', motion' if motion else ''}) -> {Path(out).name}")
            return layout
    return None


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("photo")
    ap.add_argument("out")
    ap.add_argument("headline")
    ap.add_argument("subline")
    ap.add_argument("--layout", default="arch")
    ap.add_argument("--fmt", default="pin")
    ap.add_argument("--kicker", default="")
    ap.add_argument("--motion", action="store_true")
    ap.add_argument("--dur", type=float, default=7.0)
    ap.add_argument("--photos", nargs="*")
    ap.add_argument("--names", nargs="*")
    ap.add_argument("--vary", help="rotation slot (pin, ig, reel_card): pick the least-recent look")
    ap.add_argument("--key", default="")
    a = ap.parse_args()
    import sys
    sys.path.insert(0, str(ROOT / "automation"))
    if a.vary:
        used = render_varied(a.vary, Path(a.photo), Path(a.out), a.headline, a.subline, fmt=a.fmt,
                             kicker=a.kicker, key=a.key or a.headline, motion=a.motion, dur=a.dur)
        print(f"layout={used}" if used else "failed")
        raise SystemExit(0 if used else 1)
    ok = render(Path(a.photo), Path(a.out), a.headline, a.subline, layout=a.layout, fmt=a.fmt,
                kicker=a.kicker, key=a.headline, motion=a.motion, dur=a.dur, photos=a.photos, names=a.names)
    print("ok" if ok else "failed")
    raise SystemExit(0 if ok else 1)

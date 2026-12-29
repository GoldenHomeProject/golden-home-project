#!/usr/bin/env python3
"""full_reel.py: full-screen 9:16 product reel, text composited over the clip.

Ian, 2026-12-22: "make all the reels ... the best as possible". The arch/poster frames gave
the product under half the screen, and their headline was still fading in during the first
second, when most viewers decide to swipe. Here the clip fills the screen and the hook is
there, full size, on frame 0. Three beats: the problem, the product, the price.

Text is three transparent PNGs (one browser start) laid over the clip by ffmpeg: about 20 s
on the Pi, against 2+ minutes for studio's frame-by-frame recording, and the clip is only
re-encoded once.
"""
from __future__ import annotations

import html
import subprocess
import tempfile
from pathlib import Path

W, H = 1080, 1920
TOP, SIDE, BOTTOM = 230, 70, 400        # clear of the Reels/Shorts header, buttons and caption
CSS = """*{margin:0;padding:0;box-sizing:border-box}
html,body{width:1080px;height:1920px;background:transparent;overflow:hidden;color:#fff}
.fade{position:absolute;inset:0;background:linear-gradient(180deg,rgba(0,0,0,.55) 0%%,rgba(0,0,0,.38) 24%%,rgba(0,0,0,0) 42%%,rgba(0,0,0,0) 72%%,rgba(0,0,0,.5) 100%%)}
.t{position:absolute;top:%dpx;left:%dpx;right:%dpx}
h1{font:800 132px/1.0 "Bricolage Grotesque",sans-serif;letter-spacing:-.025em;text-wrap:balance;text-shadow:0 4px 30px rgba(0,0,0,.45)}
.tag,.price{display:inline-block;background:#F2B233;color:#1b1406}
.tag{margin-top:34px;border-radius:14px;padding:18px 26px;font:700 42px/1 Montserrat,sans-serif}
.price{border-radius:24px;padding:26px 38px;font:800 124px/1 "Bricolage Grotesque",sans-serif;letter-spacing:-.025em}
.cta{margin-top:32px;font:700 56px/1.15 Montserrat,sans-serif;text-shadow:0 3px 18px rgba(0,0,0,.6)}
.brand{position:absolute;left:%dpx;bottom:%dpx;font:400 42px/1 "DM Serif Display",serif;text-shadow:0 2px 12px rgba(0,0,0,.7)}
""" % (TOP, SIDE, SIDE, SIDE, BOTTOM)
FIT = """()=>{const h=document.querySelector('h1');let s=132;
while(h&&s>60&&(h.getBoundingClientRect().height>s*3.2||h.scrollWidth>h.clientWidth+1)){s-=4;h.style.fontSize=s+'px'}
const t=document.querySelector('.tag');if(t){t.style.whiteSpace='nowrap';let z=42;
while(z>28&&t.getBoundingClientRect().right>1010){z-=1;t.style.fontSize=z+'px'}}}"""


def _overlays(head: str, name: str, proof: str, price: str, cta: str, td: Path) -> list[Path]:
    from playwright.sync_api import sync_playwright
    import studio
    e = html.escape
    bodies = [f"<h1>{e(head)}</h1>",
              f"<h1>{e(name)}</h1>" + (f'<div class="tag">{e(proof)}</div>' if proof else ""),
              f'<div class="price">{e(price)}</div><div class="cta">{e(cta)}</div>']
    out = []
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        pg = b.new_page(viewport={"width": W, "height": H})
        for i, body in enumerate(bodies):
            f = td / f"b{i}.html"
            f.write_text(f'<!doctype html><meta charset="utf-8"><style>{studio._font_face()}{CSS}</style>'
                         f'<div class="fade"></div><div class="t">{body}</div><div class="brand">Golden Home</div>')
            pg.goto(f.as_uri(), wait_until="load")
            pg.evaluate("document.fonts.ready")
            pg.evaluate(FIT)
            png = td / f"b{i}.png"
            pg.screenshot(path=str(png), omit_background=True)
            out.append(png)
        b.close()
    return out


def compose(clip: Path, out: Path, dur: float, speed: float, head: str, beats: tuple) -> bool:
    """clip: any tall clip. speed: setpts factor (>1 slows it). beats: (name, proof, price, cta)."""
    a, b = round(dur * .34, 2), round(dur * .68, 2)
    with tempfile.TemporaryDirectory() as t:
        o = _overlays(head, *beats, Path(t))
        smooth = ("minterpolate=fps=30:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"
                  if speed > 1.05 else "fps=30")
        fc = (f"[0:v]setpts={speed:.3f}*PTS,{smooth},scale={W}:{H}:force_original_aspect_ratio=increase:"
              f"flags=lanczos,crop={W}:{H}{',unsharp=5:5:0.6' if speed != 1.0 else ''},tpad=stop_mode=clone:stop_duration=4,setsar=1[v];"
              f"[v][1:v]overlay=enable='lt(t,{a})'[x];[x][2:v]overlay=enable='gte(t,{a})*lt(t,{b})'[y];"
              f"[y][3:v]overlay=enable='gte(t,{b})',format=yuv420p[z]")
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(clip)]
        for p in o:
            cmd += ["-i", str(p)]
        r = subprocess.run(cmd + ["-filter_complex", fc, "-map", "[z]", "-t", f"{dur:.2f}", "-r", "30",
                                  "-c:v", "libx264", "-preset", "medium", "-crf", "19",
                                  "-movflags", "+faststart", str(out)],
                           capture_output=True, text=True, timeout=600)
        if r.returncode:
            print(f"  [full] ffmpeg failed: {r.stderr[-300:]}")
        return r.returncode == 0 and out.exists()


def detail_boxes(photo: Path, name: str, feature: str) -> list[tuple[float, float, float]]:
    """Two close-up framings (centre x, centre y, width; fractions of the photo), or []."""
    import json
    import re
    from pinterest_pipeline import _claude_text
    out = _claude_text(
        f"Read the image file {photo}. It shows: {name}. Pick two tight 9:16 close-ups of the PRODUCT for the first "
        f"second of a video. First: where its texture or material shows best. Second: where this feature shows best: "
        f"{feature} (if it cannot be seen, another good-looking part of the product). Product fills each close-up, no "
        "background-only area, nothing that looks wrong. Fractions of the image, 0-1, width 0.45-0.65. Reply ONLY JSON: "
        '[{"cx":0.5,"cy":0.6,"w":0.5},{"cx":0.5,"cy":0.8,"w":0.55}]', tools=True)
    try:
        return [(float(b["cx"]), float(b["cy"]), min(.7, max(.42, float(b["w"]))))
                for b in json.loads(re.search(r"\[.*\]", out, re.S).group())][:2]
    except (AttributeError, ValueError, KeyError, TypeError):
        return []


def cut_in(photo: Path, clip: Path, boxes: list, out: Path, dur: float) -> bool:
    """Close-up, full view, close-up, full view (Marketing, 2026-12-29: one slow 13 s shot of a plain curtain,
    with 85% of Shorts viewers swiping away). The close-ups are crops of our own checked photo."""
    from PIL import Image
    n = [1.4, round(dur * .34 - 1.4, 2), 1.6]
    n.append(round(dur - sum(n), 2))
    if len(boxes) < 2 or min(n) < .8:
        return False
    with tempfile.TemporaryDirectory() as t, Image.open(photo) as im:
        im = im.convert("RGB")
        cmd = ["ffmpeg", "-y", "-loglevel", "error"]
        from PIL import ImageFilter
        # local sharpening only: a contrast stretch turned a white curtain charcoal (12/29)
        crisp = ImageFilter.UnsharpMask(radius=2, percent=70, threshold=1)
        for i, box in enumerate(boxes[:2]):
            f = Path(t) / f"d{i}.png"
            if isinstance(box, Path):          # a ready 9:16 crop of another checked photo of ours
                crop = Image.open(box).convert("RGB")
                crop.filter(crisp).resize((W * 2, H * 2), Image.LANCZOS).save(f)
                cmd += ["-i", str(f)]
                continue
            cx, cy, w = box
            cw = im.width * w
            ch = cw * H / W
            x, y = min(max(cx * im.width - cw / 2, 0), im.width - cw), min(max(cy * im.height - ch / 2, 0), im.height - ch)
            crop = im.crop((round(x), round(y), round(x + cw), round(y + ch)))
            crop.filter(crisp).resize((W * 2, H * 2), Image.LANCZOS).save(f)
            cmd += ["-i", str(f)]
        cmd += ["-i", str(clip)]
        src = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                    str(clip)], capture_output=True, text=True).stdout.strip() or 4)
        k = max(1.0, (n[1] + n[3]) / src)
        push = lambda i, s_, z0, z1: (f"[{i}:v]zoompan=z='{z0}+({z1}-{z0})*on/{round(s_ * 30)}':x='iw/2-iw/zoom/2':"
                                      f"y='ih/2-ih/zoom/2':d={round(s_ * 30)}:s={W}x{H}:fps=30,setsar=1,format=yuv420p")
        fc = (f"{push(0, n[0], 1.0, 1.08)}[a];{push(1, n[2], 1.08, 1.0)}[c];"
              f"[2:v]setpts={k:.3f}*PTS,minterpolate=fps=30:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1,"
              f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},unsharp=5:5:0.6,setsar=1,"
              f"format=yuv420p,tpad=stop_mode=clone:stop_duration=2,split[v1][v2];"
              f"[v1]trim=0:{n[1]},setpts=PTS-STARTPTS[b];[v2]trim={n[1]}:{n[1] + n[3]:.2f},setpts=PTS-STARTPTS[d];"
              "[a][b][c][d]concat=n=4:v=1[z]")
        r = subprocess.run(cmd + ["-filter_complex", fc, "-map", "[z]", "-r", "30", "-c:v", "libx264", "-preset",
                                  "veryfast", "-crf", "14", str(out)], capture_output=True, text=True, timeout=600)
        if r.returncode:
            print(f"  [full] cuts failed: {r.stderr[-300:]}")
        return r.returncode == 0 and out.exists()

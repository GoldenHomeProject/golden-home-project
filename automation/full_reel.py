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
              f"flags=lanczos,crop={W}:{H},unsharp=5:5:0.6,tpad=stop_mode=clone:stop_duration=4,setsar=1[v];"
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

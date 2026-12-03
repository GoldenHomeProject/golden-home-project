#!/usr/bin/env python3
"""end_card.py — the last ~2 s of a video becomes a "where to buy" card.

Why (2026-12-03): YouTube Shorts descriptions don't make links clickable, so a
viewer who likes the product has nowhere to tap. The final seconds blur and dim
the video (motion keeps playing underneath) and show the site address, where
links.html lists every product from recent videos.

The video keeps its length (no dead frames to hurt loop/retention). Any failure
returns False and the caller uploads the original file unchanged.

  python3 automation/end_card.py in.mp4 out.mp4
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FONT = ROOT / "assets" / "fonts" / "DMSerifDisplay-Regular.ttf"
SITE = "goldenhomeproject.com"
LEAD = "Links to everything in this video"


def _probe(src: Path) -> tuple[float, int, int]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height:format=duration", "-of", "default=nw=1", str(src)],
        capture_output=True, text=True, timeout=60).stdout
    kv = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    return float(kv["duration"]), int(kv["width"]), int(kv["height"])


def _text_png(w: int, h: int, out: Path) -> None:
    """Transparent overlay: a lead line and the site address on a white pill.
    Drawn with Pillow (not ffmpeg drawtext, which many ffmpeg builds lack)."""
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    big = ImageFont.truetype(str(FONT), max(24, w // 14))
    small = ImageFont.truetype(str(FONT), max(16, w // 22))
    cx, cy = w / 2, h * 0.50
    # lead line
    lb = d.textbbox((0, 0), LEAD, font=small)
    lx, ly = cx - (lb[2] - lb[0]) / 2 - lb[0], cy - h * 0.035 - (lb[3] - lb[1]) - lb[1]
    sh = max(2, w // 360)
    d.text((lx + sh, ly + sh), LEAD, font=small, fill=(0, 0, 0, 130))  # legible on light layouts
    d.text((lx, ly), LEAD, font=small, fill=(255, 255, 255, 250))
    # site pill
    sb = d.textbbox((0, 0), SITE, font=big)
    tw, th = sb[2] - sb[0], sb[3] - sb[1]
    px, py = w * 0.045, th * 0.55
    box = (cx - tw / 2 - px, cy, cx + tw / 2 + px, cy + th + 2 * py)
    d.rounded_rectangle(box, radius=(box[3] - box[1]) / 2, fill=(255, 255, 255, 245))
    d.text((cx - tw / 2 - sb[0], cy + py - sb[1]), SITE, font=big, fill=(43, 36, 32, 255))
    img.save(out)


def add_end_card(src: Path, dst: Path, card_s: float = 2.2) -> bool:
    if not shutil.which("ffmpeg") or not FONT.exists():
        print("  [end-card] skipped: ffmpeg or font missing")
        return False
    try:
        dur, w, h = _probe(src)
        if dur < 5:
            print(f"  [end-card] skipped: video only {dur:.1f}s")
            return False
        card_s = min(card_s, dur * 0.25)
        start = dur - card_s
        png = Path(dst).with_suffix(".card.png")
        _text_png(w, h, png)
        fc = (f"[0:v]split[a][b];[b]boxblur=22:2,eq=brightness=-0.28:saturation=0.85[bb];"
              f"[bb][1:v]overlay=format=auto,format=yuva420p,"
              f"fade=t=in:st={start:.3f}:d=0.35:alpha=1[c];"
              f"[a][c]overlay=format=auto,format=yuv420p[v]")
        r = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-loop", "1", "-i", str(png),
             "-filter_complex", fc, "-map", "[v]", "-map", "0:a?", "-shortest",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-c:a", "copy",
             "-movflags", "+faststart", str(dst)],
            capture_output=True, text=True, timeout=600)
        png.unlink(missing_ok=True)
        ok = r.returncode == 0 and dst.exists() and dst.stat().st_size > 50_000
        if ok:
            new_dur = _probe(dst)[0]
            ok = abs(new_dur - dur) < 0.5
        if not ok:
            print(f"  [end-card] failed: {(r.stderr or '').strip()[-300:]}")
        return ok
    except Exception as e:  # noqa: BLE001 — never block a post over the card
        print(f"  [end-card] failed: {str(e)[:200]}")
        return False


if __name__ == "__main__":
    ok = add_end_card(Path(sys.argv[1]), Path(sys.argv[2]))
    print("ok" if ok else "failed")
    raise SystemExit(0 if ok else 1)

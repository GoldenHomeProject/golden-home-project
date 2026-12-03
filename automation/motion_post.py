#!/usr/bin/env python3
"""motion_post.py — a designed product VIDEO post, made on the Pi with no approval step.

Ian, 2026-12-02: "make more videos, maybe you can automate the pi for the canva?". Canva's
AI video only runs inside a Claude session with Ian's approval each time, so the Pi gets
its own free motion source instead: Wan 2.2 image-to-video on a Hugging Face ZeroGPU
Space turns our AI product photo into ~4 s of real camera motion (tested 2026-12-02:
640x640, ~45 s). studio.py then plays that clip inside one of the designed layouts
(arch frame, magazine cover, polaroid) with the animated headline, and a music bed
from social/music goes under it.

Free-tier limit: ZeroGPU allows only a few clips a day, so this makes ONE post a day.
If the Space refuses, the caller posts the still image as before.

  python3 automation/motion_post.py photo.jpg out.mp4 "Headline" "Trending on Amazon · Under $30" --key ASIN
"""
from __future__ import annotations

import argparse
import random
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "automation"))
HF_PY = Path.home() / ".ghp-presenter" / "venv" / "bin" / "python"
MUSIC = ROOT / "social" / "music"
SPACE = "zerogpu-aoti/wan2-2-fp8da-aoti-faster"

WAN = r'''
import sys, shutil, pathlib
from gradio_client import Client, handle_file
tok = (pathlib.Path.home() / ".ghp-presenter" / ".hf_token").read_text().strip()
c = Client(sys.argv[1], token=tok, verbose=False)
r = c.predict(input_image=handle_file(sys.argv[2]), prompt=sys.argv[4], steps=6,
              duration_seconds=4, api_name="/generate_video")
v = r[0]["video"] if isinstance(r[0], dict) else r[0]
shutil.copy(v, sys.argv[3]); print("ok")
'''

PROMPT = ("slow smooth camera push-in toward the product, soft natural light shifts gently "
          "across it, the product stays perfectly still, sharp and unchanged in shape and "
          "colour, realistic home video, no people, no hands, no text")


def wan_clip(photo: Path, out: Path) -> bool:
    if not HF_PY.exists():
        return False
    try:
        r = subprocess.run([str(HF_PY), "-c", WAN, SPACE, str(photo), str(out), PROMPT],
                           capture_output=True, text=True, timeout=420)
        ok = r.returncode == 0 and out.exists() and out.stat().st_size > 50_000
        if not ok:
            print(f"  [motion] wan refused: {(r.stderr or r.stdout).strip()[-200:]}")
        return ok
    except Exception as e:  # noqa: BLE001
        print(f"  [motion] wan failed: {str(e)[:160]}")
        return False


PARALLAX_DIR = Path.home() / ".ghp-parallax"


def parallax_clip(photo: Path, out: Path, key: str, dur: float = 8.0) -> bool:
    """Fallback when the Wan quota is spent: a 2.5D depth-parallax camera move made on the
    Pi's CPU (Depth Anything V2 Small). parallax.py rotates 7 camera moves x 3 light styles,
    least-recently-used first (~/.ghp-parallax/move_history.json), so posts don't repeat."""
    py, script = PARALLAX_DIR / "venv" / "bin" / "python", ROOT / "automation" / "parallax.py"
    if not (py.exists() and script.exists()):
        return False
    try:
        r = subprocess.run([str(py), "-I", str(script), str(photo), str(out), "--key", key, "--dur", f"{dur:.1f}",
                            "--history", str(PARALLAX_DIR / "move_history.json")],
                           capture_output=True, text=True, timeout=1500)
        ok = r.returncode == 0 and out.exists() and out.stat().st_size > 50_000
        print(f"  [motion] parallax {(r.stdout.strip().splitlines() or ['?'])[-1] if ok else 'failed: ' + (r.stderr or '').strip()[-200:]}")
        return ok
    except Exception as e:  # noqa: BLE001
        print(f"  [motion] parallax failed: {str(e)[:160]}")
        return False


def make(photo: Path, out: Path, headline: str, subline: str, *, key: str = "",
         kind: str = "ig_motion", dur: float = 8.0, kicker: str = "",
         clip: Path | None = None,
         options: tuple[str, ...] = ("arch", "magazine", "poster", "spotlight")) -> str | None:
    """Returns the layout used, or None (caller falls back to the still post).
    `clip`: a ready-made motion clip (e.g. the Mac's depth-parallax render) used
    instead of asking the Wan Space — no ZeroGPU quota spent."""
    import studio
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        raw, webm, silent = td / "wan.mp4", td / "clip.webm", td / "silent.mp4"
        if clip:
            raw = Path(clip)
        elif not wan_clip(Path(photo), raw) and not parallax_clip(Path(photo), raw, key or headline, dur):
            return None
        # stretch the 4 s clip over the post (slow, calm motion), upscale once with lanczos,
        # all-intra VP9 so Chromium can seek to every frame exactly
        src = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                    "-of", "csv=p=0", str(raw)], capture_output=True,
                                   text=True).stdout.strip() or 4)
        k = max(1.0, dur / max(src, 1))
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw), "-vf",
                        f"setpts={k:.3f}*PTS,fps=30,scale=1080:-2:flags=lanczos", "-an",
                        "-c:v", "libvpx-vp9", "-g", "1", "-crf", "28", "-b:v", "0",
                        "-deadline", "realtime", "-cpu-used", "8", str(webm)], check=True, timeout=300)
        used = studio.render_varied(kind, Path(photo), silent, headline, subline, fmt="story",
                                    kicker=kicker, key=key, motion=True, dur=dur,
                                    options=options, video=webm)
        if not used:
            return None
        beds = sorted(MUSIC.glob("*.mp3"))
        if beds:
            bed = random.Random(key or headline).choice(beds)
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(silent), "-i", str(bed),
                            "-filter_complex", f"[1:a]atrim=0:{dur},volume=0.55,afade=t=in:d=0.6,"
                            f"afade=t=out:st={dur - 1.2}:d=1.2[a]", "-map", "0:v", "-map", "[a]",
                            "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-shortest",
                            "-movflags", "+faststart", str(out)], check=True, timeout=120)
        else:
            Path(out).write_bytes(silent.read_bytes())
        return used if Path(out).exists() else None


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("photo")
    ap.add_argument("out")
    ap.add_argument("headline")
    ap.add_argument("subline")
    ap.add_argument("--key", default="")
    ap.add_argument("--kind", default="ig_motion")
    ap.add_argument("--dur", type=float, default=8.0)
    a = ap.parse_args()
    used = make(Path(a.photo), Path(a.out), a.headline, a.subline, key=a.key, kind=a.kind, dur=a.dur)
    print(f"layout={used}" if used else "failed")
    raise SystemExit(0 if used else 1)

#!/usr/bin/env python3
"""parallax.py — free, unlimited "camera push-in" clip from one product photo.

Depth Anything V2 Small (~100 MB, runs on CPU/MPS in seconds) estimates depth; the
camera then glides in with near things moving more than far ones (2.5D parallax)
and a soft light band drifts across. The product is the real photo, so it can't
warp the way generated video can.

  python parallax.py photo.jpg out.mp4 [--dur 10] [--size 1080]
"""
from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from PIL import Image, ImageFilter
from transformers import pipeline


def depth_map(img: Image.Image) -> np.ndarray:
    pipe = pipeline("depth-estimation", model="depth-anything/Depth-Anything-V2-Small-hf")
    d = pipe(img)["depth"]  # PIL, larger = nearer
    d = d.resize(img.size, Image.BICUBIC).filter(ImageFilter.GaussianBlur(radius=img.size[0] / 90))
    a = np.asarray(d, dtype=np.float32)
    lo, hi = np.percentile(a, 2), np.percentile(a, 98)
    return np.clip((a - lo) / max(hi - lo, 1e-6), 0, 1)


def ease(t: np.ndarray | float) -> float:
    return 0.5 - 0.5 * np.cos(np.pi * t)


# Camera moves: zoom(t) and lateral pan(t) for t in 0..1 (eased). Near pixels move more.
MOVES = {
    "push_in":    {"zoom": lambda t: 1 + 0.10 * t,        "pan": lambda t: (0.02 * (t - .5), 0.008 * (t - .5))},
    "pull_out":   {"zoom": lambda t: 1.12 - 0.11 * t,     "pan": lambda t: (-0.015 * (t - .5), 0.0)},
    "pan_right":  {"zoom": lambda t: 1.07,                "pan": lambda t: (0.06 * (t - .5), 0.0)},
    "pan_left":   {"zoom": lambda t: 1.07,                "pan": lambda t: (-0.06 * (t - .5), 0.0)},
    "rise":       {"zoom": lambda t: 1.06 + 0.03 * t,     "pan": lambda t: (0.0, -0.05 * (t - .5))},
    "sway":       {"zoom": lambda t: 1.07,                "pan": lambda t: (0.035 * np.sin(2 * np.pi * t), 0.006 * np.sin(4 * np.pi * t))},
    "focus_pull": {"zoom": lambda t: 1 + 0.05 * t,        "pan": lambda t: (0.0, 0.0), "focus": True},
}
LIGHTS = {
    "sweep": lambda t, xs, ys: 1 + 0.05 * torch.exp(-(((xs + ys) / 1.414 - (-1.4 + 2.8 * t)) ** 2) / 0.35),
    "glow":  lambda t, xs, ys: 1 + 0.035 * np.sin(2 * np.pi * t) * torch.exp(-(xs ** 2 + ys ** 2) / 0.8),
    "none":  lambda t, xs, ys: 1.0,
}


def pick(key: str, history: Path | None) -> tuple[str, str]:
    """Least-recently-used move (never the last 4), random light; recorded in history."""
    import json
    import random
    hist = []
    if history and history.exists():
        try:
            hist = json.loads(history.read_text())
        except ValueError:
            hist = []
    rnd = random.Random(key)
    fresh = [m for m in MOVES if m not in hist[-4:]] or list(MOVES)
    move = rnd.choice(fresh)
    light = rnd.choice(list(LIGHTS))
    if history:
        history.write_text(json.dumps((hist + [move])[-12:]))
    return move, light


def render(photo: str, out: str, dur: float = 10.0, size: int = 1080, fps: int = 30,
           move: str = "push_in", light: str = "sweep") -> None:
    img = Image.open(photo).convert("RGB")
    s = min(img.size)
    img = img.crop(((img.width - s) // 2, (img.height - s) // 2,
                    (img.width + s) // 2, (img.height + s) // 2))
    dep = depth_map(img)
    src = torch.from_numpy(np.asarray(img, dtype=np.float32) / 255).permute(2, 0, 1)[None]
    dep_t = torch.from_numpy(dep)[None, None]
    src = F.interpolate(src, size=(size, size), mode="bicubic", align_corners=False).clamp(0, 1)
    dep_t = F.interpolate(dep_t, size=(size, size), mode="bilinear", align_corners=False)[0, 0]

    ys, xs = torch.meshgrid(torch.linspace(-1, 1, size), torch.linspace(-1, 1, size), indexing="ij")
    n = int(dur * fps)
    proc = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{size}x{size}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-crf", "16",
         "-preset", "medium", "-pix_fmt", "yuv420p", "-movflags", "+faststart", out],
        stdin=subprocess.PIPE)
    mv = MOVES[move]
    lt = LIGHTS[light]
    blur = None
    if mv.get("focus"):
        k = max(3, size // 60) | 1
        blur = F.avg_pool2d(F.avg_pool2d(src, k, 1, k // 2, count_include_pad=False), k, 1, k // 2,
                            count_include_pad=False)
    for i in range(n):
        t = float(ease(i / max(n - 1, 1)))
        zoom = mv["zoom"](t)
        px, py = mv["pan"](t)
        z = 1.07 * (1 + (zoom - 1) * (0.45 + 1.1 * dep_t))   # near pixels move more
        gx = xs / z - px * (0.35 + dep_t)
        gy = ys / z - py * (0.35 + dep_t)
        grid = torch.stack([gx, gy], dim=-1)[None]
        f = F.grid_sample(src, grid, mode="bicubic", padding_mode="border", align_corners=False)
        if blur is not None:   # background slowly falls out of focus, product stays sharp
            b = F.grid_sample(blur, grid, mode="bilinear", padding_mode="border", align_corners=False)
            far = (1 - dep_t).clamp(0, 1) ** 1.5 * t
            f = f * (1 - far) + b * far
        f = (f[0] * lt(t, xs, ys)).clamp(0, 1)
        proc.stdin.write((f.permute(1, 2, 0).numpy() * 255 + 0.5).astype(np.uint8).tobytes())
    proc.stdin.close()
    proc.wait()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("photo")
    ap.add_argument("out")
    ap.add_argument("--dur", type=float, default=10.0)
    ap.add_argument("--size", type=int, default=1080)
    ap.add_argument("--move", choices=list(MOVES), help="default: least-recently-used")
    ap.add_argument("--light", choices=list(LIGHTS))
    ap.add_argument("--key", default="")
    ap.add_argument("--history", type=Path, default=Path(__file__).with_name("move_history.json"))
    a = ap.parse_args()
    mv, lt = pick(a.key or a.photo, a.history) if not a.move else (a.move, a.light or "sweep")
    render(a.photo, a.out, a.dur, a.size, move=mv, light=a.light or lt)
    print(f"ok move={mv} light={a.light or lt}")

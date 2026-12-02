#!/usr/bin/env python3
"""hf_image.py — FLUX.2 [klein] 4B on Hugging Face (free ZeroGPU), the backup image source.

Cloudflare's free 10,000 neurons/day ran out before the 06:10 pins on 2026-12-01 and every
render 429'd. The SAME model (black-forest-labs/FLUX.2-klein-4B, 4-step distilled) is a
public Space, so a Cloudflare failure now falls through to it instead of to a plain pin.
Tested 2026-12-02: 1024x1024 in ~15 s.

Runs in ~/.ghp-presenter/venv (has gradio_client 2.5.0; token in ~/.ghp-presenter/.hf_token).
Writes whatever the Space returns (WebP); the caller converts.
  ~/.ghp-presenter/venv/bin/python automation/hf_image.py "<prompt>" out.webp 1024 1024
"""
import shutil
import sys
from pathlib import Path

SPACE = "black-forest-labs/FLUX.2-klein-4B"


def main() -> int:
    prompt, out = sys.argv[1], Path(sys.argv[2])
    w = max(256, min(1024, int(sys.argv[3]) if len(sys.argv) > 3 else 1024))
    h = max(256, min(1024, int(sys.argv[4]) if len(sys.argv) > 4 else 1024))
    from gradio_client import Client
    tok = (Path.home() / ".ghp-presenter" / ".hf_token").read_text().strip()
    c = Client(SPACE, token=tok, verbose=False)
    r = c.predict(prompt=prompt[:1500], input_images=[], mode_choice="Distilled (4 steps)",
                  seed=0, randomize_seed=True, width=w, height=h, num_inference_steps=4,
                  guidance_scale=1.0, prompt_upsampling=False, api_name="/infer")
    src = r[0]["path"] if isinstance(r[0], dict) else r[0]
    shutil.copy(src, out)
    print(f"ok {w}x{h}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

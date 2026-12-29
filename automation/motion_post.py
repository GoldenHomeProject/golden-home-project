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
import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "automation"))
HF_PY = Path.home() / ".ghp-presenter" / "venv" / "bin" / "python"
# Public-domain (CC0) beds since 2026-12-04: 8 tracks instead of 2, no credit line needed
# (social/music/cc0/LICENSE.md). Outputs are tagged so music_credit.needed() can tell.
MUSIC = ROOT / "social" / "music" / "cc0"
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


ACTION_KEEP = (" The product keeps exactly the same size, shape, colour and design throughout. "
               "Static camera, realistic home video, no people, no hands, no text.")


def wan_clip(photo: Path, out: Path, prompt: str = PROMPT) -> bool:
    """Wan 2.2 i2v on the free ZeroGPU Space (~2 clips/day). With an `action` prompt it shows
    the product actually doing something (lid opening, blanket settling): LTX on the Mac
    can't — its action tests morphed the product (2026-12-04)."""
    if not HF_PY.exists():
        return False
    try:
        r = subprocess.run([str(HF_PY), "-c", WAN, SPACE, str(photo), str(out), prompt],
                           capture_output=True, text=True, timeout=420)
        ok = r.returncode == 0 and out.exists() and out.stat().st_size > 50_000
        if not ok:
            print(f"  [motion] wan refused: {(r.stderr or r.stdout).strip()[-200:]}")
        return ok
    except Exception as e:  # noqa: BLE001
        print(f"  [motion] wan failed: {str(e)[:160]}")
        return False


PARALLAX_DIR = Path.home() / ".ghp-parallax"
LTX_DIR = Path.home() / ".ghp-ltx"          # the Mac's nightly LTX clips land in clips/<key>/<move>.mp4
# English-locked edge-tts voices only: the Multilingual ones drift into non-English sounds
# on brand names (reel_producer.render_voiceover, 2026-06-04). Rotated so posts don't sound alike.
VOICES = ("en-US-AvaNeural", "en-US-AndrewNeural", "en-US-EmmaNeural", "en-US-BrianNeural")
LAST: dict = {}                              # what the last make() used (source, shots, voice)


def _state() -> dict:
    try:
        return json.loads((LTX_DIR / "used.json").read_text())
    except (OSError, ValueError):
        return {}


def _save_state(st: dict) -> None:
    LTX_DIR.mkdir(parents=True, exist_ok=True)
    (LTX_DIR / "used.json").write_text(json.dumps(st))


def ltx_shots(key: str, n: int = 3) -> list[Path]:
    """Up to n different camera moves of this product from the Mac's LTX pool, the
    least-used first, so the same product posted twice gets a different cut."""
    clips = [c for c in sorted((LTX_DIR / "clips" / key).glob("*.mp4")) if c.stat().st_size > 50_000]
    if n >= 2 and len(clips) == 1:      # the other move was rejected: glide in, then back out
        return clips * 2
    if len(clips) < min(n, 2):
        return []
    st = _state()
    used = st.get(key, [])
    rnd = random.Random(f"{key}{len(used)}")
    pick = sorted(clips, key=lambda c: (used.count(c.stem), rnd.random()))[:n]
    st[key] = (used + [c.stem for c in pick])[-30:]
    _save_state(st)
    return pick


def voiceover(text: str, out: Path, key: str) -> float:
    """edge-tts voice (free, no key) in the least-recently-used voice. Returns seconds, 0 on failure."""
    st = _state()
    hist = st.get("_voices", [])
    secs = 0.0
    # Try every voice: one can be down while the rest work (Andrew returned no audio, 2026-12-22).
    for voice in sorted(VOICES, key=lambda v: (hist[::-1].index(v) * -1 if v in hist else -99,
                                               random.Random(key + v).random())):
        try:
            subprocess.run(["/usr/bin/python3", "-m", "edge_tts", "--voice", voice, "--rate", "+4%",
                            "--text", text, "--write-media", str(out)], check=True,
                           capture_output=True, timeout=60)
            secs = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                         "-of", "csv=p=0", str(out)], capture_output=True,
                                        text=True).stdout.strip() or 0)
        except Exception as e:  # noqa: BLE001
            print(f"  [motion] voice {voice} failed: {type(e).__name__}")
            secs = 0.0
        if secs > 1:
            break
    else:
        return 0.0
    st["_voices"] = (hist + [voice])[-8:]
    _save_state(st)
    LAST["voice"] = voice
    print(f"  [motion] voice {voice} {secs:.1f}s")
    return secs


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
         clip: Path | None = None, voice: str = "", action: Path | None = None,
         options: tuple[str, ...] = ("arch", "poster"),
         beats: tuple | None = None) -> str | None:
    """Returns the layout used, or None (caller falls back to the still post).
    `clip`: a ready-made motion clip (e.g. the Mac's depth-parallax render) used
    instead of asking the Wan Space — no ZeroGPU quota spent.
    Source order: the Mac's LTX pool (2-3 camera moves cut together) -> Wan (HF quota)
    -> Pi depth parallax. `voice`: optional voiceover text (music drops under it).
    `action`: a Wan clip of the product in use; it follows one LTX camera move (reversed,
    so both meet on the photo frame): the camera glides in, then the product moves."""
    import studio
    LAST.clear()
    from PIL import Image
    with Image.open(photo) as _im:
        tall = bool(beats) and _im.height > _im.width * 1.4
    # A tall photo makes tall clips, which fill the 9:16 screen (full_reel.py, 2026-12-22).
    fit = ("scale=480:832:force_original_aspect_ratio=increase,crop=480:832" if tall else "scale=512:512")
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        raw, webm, silent, vo = td / "wan.mp4", td / "clip.webm", td / "silent.mp4", td / "vo.mp3"
        vo_s = voiceover(voice, vo, key or headline) if voice else 0.0
        if vo_s:
            dur = min(max(dur, vo_s + 1.2), 15.0)
        action = Path(action) if action and Path(action).exists() else None
        shots = [] if clip else ltx_shots(key or headline, 1 if action else 2)
        if action and shots:
            shots = [shots[0], action]
        if clip:
            raw = Path(clip)
            LAST["source"] = "given"
        elif action and len(shots) < 2:
            raw = action
            LAST["source"] = "action"
        elif shots:
            # Every LTX clip STARTS on the product photo and moves away from it, so hard cuts
            # snapped back to the start pose each time (Ian 2026-12-03: "harsh and jerky and
            # jumps around"). Play move A in reverse (it ends on the photo frame), then move B
            # forward from that same frame: one continuous camera move, no jump. A short fade
            # at the join smooths the change of direction.
            a_len = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                          "-of", "csv=p=0", str(shots[0])], capture_output=True,
                                         text=True).stdout.strip() or 4)
            fade = 0.35
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(shots[0]), "-i", str(shots[1]),
                            "-filter_complex",
                            # fps AFTER reverse: reverse leaves the frame rate unset and xfade refuses it
                            f"[0:v]{fit},setsar=1,reverse,setpts=PTS-STARTPTS,fps=24[a];"
                            f"[1:v]{fit},setsar=1,setpts=PTS-STARTPTS,"
                            + ("minterpolate=fps=24:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"
                               if action else "fps=24") + "[b];"
                            f"[a][b]xfade=transition=fade:duration={fade}:offset={a_len - fade:.3f}[v]",
                            "-map", "[v]", "-c:v", "libx264", "-crf", "16", "-preset", "veryfast", str(raw)],
                           check=True, timeout=300)
            LAST.update(source="ltx+action" if action else "ltx", shots=[c.stem for c in shots])
            print(f"  [motion] joined at the photo: {shots[0].stem} (reversed) -> {shots[1].stem}"
                  f"{' (Wan action)' if action else ''}")
        elif wan_clip(Path(photo), raw):
            LAST["source"] = "wan"
        elif parallax_clip(Path(photo), raw, key or headline, dur):
            LAST["source"] = "parallax"
        else:
            return None
        # fit the clip to the post (a single 4 s clip is slowed for calm motion; a multi-shot
        # cut is retimed to the post length), upscale once with lanczos, all-intra VP9 so
        # Chromium can seek to every frame exactly
        src = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                    "-of", "csv=p=0", str(raw)], capture_output=True,
                                   text=True).stdout.strip() or 4)
        k = min(max(0.8, dur / max(src, 1)), 2.5) if shots else max(1.0, dur / max(src, 1))
        if tall:
            import full_reel
            cut, boxes = td / "cut.mp4", full_reel.detail_boxes(Path(photo), beats[0], beats[1])
            if boxes and full_reel.cut_in(Path(photo), raw, boxes, cut, dur):
                raw, k = cut, 1.0
                LAST["closeups"] = boxes
            used = "full" if full_reel.compose(raw, silent, dur, k, headline, beats) else None
        else:
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw), "-vf",
                            # slowed clips get real in-between frames (motion interpolation), not
                            # duplicated ones: Wan is 16 fps and stepped visibly when slowed (12/4)
                            f"setpts={k:.3f}*PTS,"
                            + ("minterpolate=fps=30:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1"
                               if k > 1.05 else "fps=30") + ",scale=1080:-2:flags=lanczos", "-an",
                            "-c:v", "libvpx-vp9", "-g", "1", "-crf", "28", "-b:v", "0",
                            "-deadline", "realtime", "-cpu-used", "8", str(webm)], check=True, timeout=300)
            used = studio.render_varied(kind, Path(photo), silent, headline, subline, fmt="story",
                                    kicker=kicker, key=key, motion=True, dur=dur,
                                    options=options, video=webm)
        if not used:
            return None
        beds = sorted(MUSIC.glob("*.mp3"))
        bed = None
        if beds:   # least-recently-used track, so consecutive videos don't share a song
            st = _state()
            hist = st.get("_beds", [])
            bed = sorted(beds, key=lambda b: (hist[::-1].index(b.name) * -1 if b.name in hist else -99,
                                              random.Random(key + b.name).random()))[0]
            st["_beds"] = (hist + [bed.name])[-6:]
            _save_state(st)
            LAST["music"] = bed.name
        tag = ["-metadata", "comment=ghp_music=cc0"] if bed and MUSIC.name == "cc0" else []
        if bed and vo_s:
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(silent), "-i", str(bed), "-i", str(vo),
                            "-filter_complex", f"[1:a]atrim=0:{dur},volume=0.10,afade=t=in:d=0.6,"
                            f"afade=t=out:st={dur - 1.2}:d=1.2[m];[2:a]adelay=400|400,volume=1.0[v];"
                            "[m][v]amix=inputs=2:duration=first:normalize=0[a]", "-map", "0:v", "-map", "[a]",
                            "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-shortest", *tag,
                            "-movflags", "+faststart", str(out)], check=True, timeout=120)
        elif bed:
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(silent), "-i", str(bed),
                            "-filter_complex", f"[1:a]atrim=0:{dur},volume=0.55,afade=t=in:d=0.6,"
                            f"afade=t=out:st={dur - 1.2}:d=1.2[a]", "-map", "0:v", "-map", "[a]",
                            "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-shortest", *tag,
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

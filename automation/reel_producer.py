"""GHP Reel Producer — renders 1080x1920 MP4 Reels from scripts.

All services used are FREE:
- Pexels Photo API (PEXELS_API_KEY) for REAL photos matching visual_prompt — preferred
- Pollinations.ai FLUX as fallback only when Pexels returns no match
- edge-tts en-US-AvaNeural for natural voiceover — no key
- ffmpeg for Ken Burns motion, text overlay, and assembly — bundled on runner
- Pillow for on-screen text composition

Output per script:
- social/reels/reel-<date>-NNN.mp4 (committed → IG fetches via raw.githubusercontent URL)
- Updates social/post_queue.json entry: status → "ready", video_url → raw URL

2026-04-30 quality pivot — faceless-but-real per CEO mandate:
- Pexels real photos preferred over AI-generated (algos downrank AI imagery)
- AvaNeural voice replaces JennyNeural (more natural cadence)
- Pollinations stays as last-resort fallback so renders never fail
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from urllib import request, parse

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).parent))
from agent_log import append_log_entry
from content_quality_gate import fabrication_match

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_DIR = ROOT / "automation" / "scripts"
REEL_DIR = ROOT / "social" / "reels"
REEL_DIR.mkdir(parents=True, exist_ok=True)
QUEUE_PATH = ROOT / "social" / "post_queue.json"
MUSIC_DIR = ROOT / "social" / "music"

# Music bed mapping — pick a track based on content mood.
# night_owl = chill, atmospheric — bedroom / sleep / bathroom / pillow
# day_bird  = soft uplifting — kitchen / organizing / before-after / pets / tech
MUSIC_MOOD_KEYWORDS = {
    "night_owl.mp3": ("pillow", "sleep", "bedroom", "bathroom", "night", "neck", "side sleeper"),
}
MUSIC_DEFAULT = "day_bird.mp3"
# -22 dB below voiceover. Math: 10^(-22/20) ≈ 0.08
MUSIC_GAIN = 0.08

RAW_URL_BASE = "https://goldenhomeproject.com"

WIDTH, HEIGHT = 1080, 1920
# Instagram/YouTube chrome: keep content out of these margins.
SAFE_TOP, SAFE_BOTTOM = 130, 300
ACCENT_COLOR = (212, 167, 69)
TEXT_COLOR = (255, 253, 247)
SHADOW_COLOR = (0, 0, 0)

# DejaVu Bold is the default on every Linux box, so anything set in it reads as
# "rendered by a script." Prefer a tighter grotesque - the workflow installs
# fonts-inter and fonts-open-sans - and keep DejaVu only as a last resort.
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/inter/Inter-Bold.ttf",
    "/usr/share/fonts/opentype/inter/Inter-Bold.otf",
    "/usr/share/fonts/truetype/open-sans/OpenSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
]


def find_font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", "").strip()


def _query_ladder(prompt: str, product: str = "") -> list:
    """Pexels queries from most to least specific.

    A single 5-word query missed so often that every frame fell through to the AI
    fallback. Pexels matches on stock-photo vocabulary, so "expandable under-sink
    organizer rack" returns nothing while "under sink organizer" and then "kitchen
    storage" do. Try the specific one first and widen only as needed - a real photo
    of roughly the right thing beats a hallucinated photo of exactly it.
    """
    p = prompt.lower()
    for cue in (
        "first-person pov", "close-up of", "tight close-up of", "shot of",
        "view of", "image of", "picture of", "photo of",
    ):
        p = p.replace(cue, " ")
    words = [w for w in p.replace(",", " ").replace("-", " ").split()
             if w and len(w) > 2 and w not in STOP_WORDS]
    ladder = []
    for n in (4, 3, 2, 1):
        q = " ".join(words[:n]).strip()
        if q and q not in ladder:
            ladder.append(q)
    # Scene prompts are written cinematically ("overhead bare feet stepping"), which
    # Pexels happily answers with bare feet on a garden step - a real photo of the
    # wrong thing. Fall back to the product itself before going generic, so a miss
    # lands on the object being sold rather than on whatever the verb suggested.
    prod_words = [w for w in (product or "").lower().replace("-", " ").split()
                  if len(w) > 2 and w not in STOP_WORDS and w.isalpha()][:6]
    if prod_words:
        # Use the TAIL of the product name, not the head: Amazon titles lead with a
        # brand ("Etekcity Digital Bathroom Scale") and no stock library has photos
        # of "etekcity". The last few words are the generic noun phrase that does
        # exist - "digital bathroom scale".
        # Product FIRST, not second. Pexels almost always returns something for a
        # cinematic verb phrase, so a scene-prompt-first ladder never reached the
        # product query at all - "overhead bare feet stepping" kept winning and the
        # reel showed feet on a garden step under the caption DIGITAL READOUT.
        ladder.insert(0, " ".join(prod_words[-3:]))
        ladder.insert(1, " ".join(prod_words[-2:]))
    # Last resort: a generic but on-brand interior query, so the worst case is
    # still a real photograph of a home rather than an invented product.
    ladder.append("tidy home interior")
    return ladder


STOP_WORDS = {
    "the", "and", "with", "for", "into", "onto", "from", "that", "this",
    "your", "their", "over", "under-", "very", "using", "used", "showing",
}


def fetch_pexels_photo(prompt: str, out_path: Path, product: str = "",
                       pick: int = 0) -> bool:
    """Search Pexels for a real portrait-orientation photo matching the prompt.

    Free key, 200 req/hr, 20k/mo — already in PEXELS_API_KEY secret.
    Returns False on miss or API failure so caller can fall back.
    """
    if not PEXELS_API_KEY:
        # This returned False silently for months. The secret existed; the workflow
        # just never passed it in, so every single frame came from the AI fallback.
        print("    ::warning:: PEXELS_API_KEY unset — real photos unavailable")
        return False
    for query in _query_ladder(prompt, product):
        if _pexels_try(query, out_path, pick):
            return True
    return False


# Terms that pull bathing/oiled/body imagery on Pexels. A home-organization brand
# must never publish those, and bath/shower product queries land on them constantly.
PEOPLE_RISK = ("bath", "shower", "spa", "skin", "body", "towel", "soap", "bathing")


def _pexels_try(query: str, out_path: Path, pick: int = 0) -> bool:
    # Bias risky queries toward the object, away from people.
    if any(w in query.lower() for w in PEOPLE_RISK):
        query = f"{query} folded stack no people product still life"
    enc = parse.quote(query)
    url = (
        f"https://api.pexels.com/v1/search?query={enc}"
        f"&per_page=12&orientation=portrait&size=large"
    )
    # Pexels 403s the bare urllib User-Agent from datacenter IPs: the identical key
    # returns 200 from the Pi (curl) and 403 from a GitHub Actions runner. Send a
    # normal UA and Accept header so the request looks like any other client.
    req = request.Request(url, headers={
        "Authorization": PEXELS_API_KEY,
        "User-Agent": "GoldenHomeProject/1.0 (+https://goldenhomeproject.com)",
        "Accept": "application/json",
    })
    try:
        with request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read())
    except Exception as e:
        print(f"    pexels search failed: {e}")
        return False
    photos = data.get("photos", []) or []
    if not photos:
        return False
    # Prefer the largest available (`original` if present, else `large2x`/`large`).
    # Every scene used photos[0], so a product-first ladder would put the identical
    # image behind all five scenes. Step through the result set instead.
    photo = photos[pick % len(photos)]
    src = photo.get("src", {}) or {}
    img_url = src.get("original") or src.get("large2x") or src.get("large")
    if not img_url:
        return False
    img_req = request.Request(img_url, headers={"User-Agent": "GHP-ReelProducer/1.0"})
    try:
        with request.urlopen(img_req, timeout=30) as r:
            img_bytes = r.read()
        if len(img_bytes) < 5000:
            raise ValueError(f"Pexels image too small ({len(img_bytes)} bytes)")
        out_path.write_bytes(img_bytes)
        print(f"    pexels hit: query='{query}' photographer={photo.get('photographer','?')}")
        return True
    except Exception as e:
        print(f"    pexels download failed: {e}")
        return False


# Attributes worth pinning: the 8/27 failure was an AI *analog dial* scale rendered
# for a *digital* one, directly contradicting the script. If the product name states
# an attribute, the image has to honour it — and the opposite goes in the negative
# prompt so the model is pushed away from it.
PRODUCT_ATTRS = [
    ("digital", "digital LED display, clear numeric readout", "analog dial, needle, gauge, clock face"),
    ("analog", "analog dial face with a needle", "digital display, LED numbers, screen"),
    ("stainless", "brushed stainless steel", "plastic, wood"),
    ("bamboo", "natural bamboo wood grain", "plastic, metal"),
    ("glass", "clear tempered glass", "opaque plastic"),
    ("wireless", "cordless, no visible cable", "cables, cords, wires"),
    ("collapsible", "folding collapsible design", "rigid fixed frame"),
    ("led", "illuminated LED lighting", "unlit, dark"),
    ("blackout", "opaque blackout fabric", "sheer, translucent"),
    ("silk", "smooth silk sheen", "matte cotton, rough texture"),
    ("ceramic", "glazed ceramic", "plastic, metal"),
]


def _attr_clauses(product: str):
    """Positive and negative clauses implied by the product name."""
    pl = (product or "").lower()
    pos, neg = [], []
    for token, positive, negative in PRODUCT_ATTRS:
        if token in pl:
            pos.append(positive)
            neg.append(negative)
    return pos, neg


HF_TOKEN = (os.environ.get("HF_TOKEN") or "").strip()
if not HF_TOKEN:
    try:
        HF_TOKEN = Path.home().joinpath(".ghp-presenter/.hf_token").read_text().strip()
    except OSError:
        HF_TOKEN = ""


def _cf_creds() -> tuple[str, str]:
    tok, acct = os.environ.get("CF_API_TOKEN", ""), os.environ.get("CF_ACCOUNT_ID", "")
    if not (tok and acct):
        env = Path.home() / ".ghp-secrets" / "cloudflare.env"   # Pi only, chmod 600
        try:
            for line in env.read_text().splitlines():
                k, _, v = line.partition("=")
                if k == "CF_API_TOKEN" and not tok:
                    tok = v.strip()
                if k == "CF_ACCOUNT_ID" and not acct:
                    acct = v.strip()
        except OSError:
            pass
    return tok, acct


# Daily Workers AI ledger (2026-12-01). The 10,000-neuron free allocation was already gone
# by the 06:10 pin run on 12/01 and nothing showed who spent it: the API token cannot read
# usage analytics, and the reel log is git-tracked, so the 06:30 reset erased it. Every
# call is now logged OUTSIDE the repo with its caller and estimated cost, and flux-2-dev
# (~3,750 a render) is refused once the day's estimate passes CF_DEV_CEILING, so one job
# can no longer starve the morning pins.
CF_LEDGER = Path.home() / ".ghp-engagement" / "cf_usage.log"
CF_DEV_CEILING = 5000


def _cf_cost(model: str, w: int, h: int, steps: int = 0) -> int:
    tiles = -(-w // 512) * -(-h // 512)
    if model == "flux-2-dev":
        return round(37.5 * tiles * 25)
    if model.startswith("flux-2-klein"):
        return round(26.05 * tiles)
    return round(4.8 * tiles + 9.6 * (steps or 4))      # flux-1-schnell


def _cf_spent_today() -> int:
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    total = 0
    try:
        for line in CF_LEDGER.read_text().splitlines():
            p = line.split("\t")
            if p[0].startswith(day) and len(p) >= 5 and p[4] == "ok":
                total += int(p[3])
    except (OSError, ValueError):
        pass
    return total


# Each morning job gets its own share (2026-12-26). The video picker (07:05) had no limit and spent
# ~8,600 on 12/26, so the next morning's pins (06:10) found nothing left: no pin was made for days.
# The shares add up to 8,000 on purpose: yesterday's use is still ageing out when each job starts.
# Hand-run scripts are not listed, so they only see the overall limit.
CF_SHARE = {"evening_auto.py": 3800, "pinterest_pipeline.py": 2800, "top_finds.py": 1400}


def cf_left() -> int:
    """Neurons left of the free 10,000. The allowance rolls over 24 hours, it does not reset at
    midnight UTC: used up 12/22 13:24Z, still 429 at 12/23 11:29Z, open at 12:05Z once the
    previous morning's use had aged out. A job in CF_SHARE never sees more than its share."""
    now = datetime.now(timezone.utc)
    cut = (now - timedelta(hours=24)).isoformat(timespec="seconds")
    # 20 h, not 24: the jobs start at the same time daily, so yesterday's run must not count.
    mine_cut = (now - timedelta(hours=20)).isoformat(timespec="seconds")
    me = Path(sys.argv[0]).name
    used = mine = 0
    try:
        for line in CF_LEDGER.read_text().splitlines():
            p = line.split("\t")
            if len(p) >= 5 and p[0] >= cut and p[4] == "ok":
                used += int(p[3])
                if p[1] == me and p[0] >= mine_cut:
                    mine += int(p[3])
    except (OSError, ValueError):
        pass
    left = 10000 - used
    # CF_EXTRA: a one-off top-up for a catch-up run, still inside the 10,000 (2026-12-28).
    extra = int(os.environ.get("CF_EXTRA", "0") or 0)
    return min(left, CF_SHARE[me] + extra - mine) if me in CF_SHARE else left


def _cf_log(model: str, cost: int, result: str) -> None:
    try:
        CF_LEDGER.parent.mkdir(parents=True, exist_ok=True)
        with CF_LEDGER.open("a") as f:
            f.write(f"{datetime.now(timezone.utc).isoformat(timespec='seconds')}\t"
                    f"{Path(sys.argv[0]).name}\t{model}\t{cost}\t{result}\n")
    except OSError:
        pass


def cf_flux(prompt: str, seed: int, out_path: Path, steps: int = 6) -> bool:
    """FLUX.1-schnell on Cloudflare Workers AI. Returns a 1024x1024 JPEG; callers crop."""
    tok, acct = _cf_creds()
    if not (tok and acct):
        return False
    cost = _cf_cost("flux-1-schnell", 1024, 1024, steps)
    import base64
    # No "seed": Cloudflare's flux-1-schnell schema rejects it (AiError 5006).
    body = json.dumps({"prompt": prompt[:2000], "steps": steps}).encode()
    req = request.Request(
        f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/@cf/black-forest-labs/flux-1-schnell",
        data=body, headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
    try:
        with request.urlopen(req, timeout=90) as r:
            d = json.loads(r.read())
        img = (d.get("result") or {}).get("image")
        if not img:
            print(f"    cloudflare flux: no image ({str(d.get('errors'))[:120]})")
            _cf_log("flux-1-schnell", cost, "noimage")
            return False
        out_path.write_bytes(base64.b64decode(img))
        _cf_log("flux-1-schnell", cost, "ok")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"    cloudflare flux failed: {str(e)[:120]}")
        _cf_log("flux-1-schnell", cost, str(getattr(e, "code", "err")))
        return False


HF_PY = Path.home() / ".ghp-presenter" / "venv" / "bin" / "python"


def hf_klein(prompt: str, out_path: Path, width: int = 1024, height: int = 1024) -> bool:
    """Backup: the same FLUX.2 klein 4B model on a free Hugging Face Space (2026-12-02).

    Used when Cloudflare refuses (daily quota gone, 429, outage). Capped at 1024 px by the
    Space; every caller's blur guard still decides whether that is big enough."""
    if not HF_PY.exists():
        return False
    s = min(1.0, 1024 / max(width, height))
    w, h = int(width * s) // 16 * 16, int(height * s) // 16 * 16
    tmp = out_path.with_suffix(".hf.webp")
    try:
        r = subprocess.run([str(HF_PY), str(Path(__file__).resolve().parent / "hf_image.py"),
                            prompt, str(tmp), str(w), str(h)],
                           capture_output=True, text=True, timeout=240)
        if r.returncode != 0 or not tmp.exists():
            print(f"    huggingface klein failed: {(r.stderr or r.stdout)[-160:]}")
            _cf_log("hf-klein-4b", 0, "fail")
            return False
        Image.open(tmp).convert("RGB").save(out_path, "JPEG", quality=95)
        _cf_log("hf-klein-4b", 0, "ok")
        print(f"    huggingface klein: ok {w}x{h}")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"    huggingface klein failed: {str(e)[:120]}")
        _cf_log("hf-klein-4b", 0, "fail")
        return False
    finally:
        tmp.unlink(missing_ok=True)


def cf_flux2(prompt: str, out_path: Path, width: int = 1024, height: int = 1024,
             model: str = "flux-2-dev") -> bool:
    """Cloudflare FLUX.2, then the Hugging Face copy of klein if Cloudflare refuses."""
    if _cf_flux2_cloudflare(prompt, out_path, width, height, model):
        return True
    return model != "flux-2-dev" and hf_klein(prompt, out_path, width, height)


def _cf_flux2_cloudflare(prompt: str, out_path: Path, width: int = 1024, height: int = 1024,
                         model: str = "flux-2-dev") -> bool:
    """FLUX.2 [dev] on Cloudflare Workers AI (multipart form, returns base64 JPEG).

    Added 2026-11-30 for product pins (Ian: "ai generated photos are fine ... create the
    high quality image"). Side-by-side on the same tumbler prompt: flux-1-schnell and
    leonardo/lucid-origin both painted fake brand lettering on the product; FLUX.2 got
    the handle, straw lid and finish right with no text. Same free account as cf_flux.

    Cost (CF pricing page, 2026-11-30): flux-2-dev bills 37.5 neurons per 512 tile PER
    STEP, ~3,750 for one 1024x1024, so the 10,000/day free allocation is ~2 images.
    flux-2-klein-4b bills 26.05 per output tile with no step charge, ~104 per 1024x1024.
    """
    tok, acct = _cf_creds()
    if not (tok and acct):
        return False
    cost = _cf_cost(model, width, height)
    if model == "flux-2-dev" and _cf_spent_today() + cost > CF_DEV_CEILING:
        print(f"    cloudflare {model}: skipped, today's estimate {_cf_spent_today()} + {cost} "
              f"> {CF_DEV_CEILING} (leaves room for the cheap model)")
        _cf_log(model, cost, "budget")
        return False
    import base64
    import uuid
    b = "----ghp" + uuid.uuid4().hex
    parts = [("prompt", prompt[:2000]), ("width", str(width)), ("height", str(height))]
    body = "".join(f"--{b}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n"
                   for k, v in parts) + f"--{b}--\r\n"
    req = request.Request(
        f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/@cf/black-forest-labs/{model}",
        data=body.encode(), headers={"Authorization": f"Bearer {tok}",
                                     "Content-Type": f"multipart/form-data; boundary={b}"})
    try:
        with request.urlopen(req, timeout=150) as r:
            raw, ct = r.read(), r.headers.get("content-type", "")
        if "json" in ct:
            d = json.loads(raw)
            img = (d.get("result") or {}).get("image")
            if not img:
                print(f"    cloudflare {model}: no image ({str(d.get('errors'))[:120]})")
                _cf_log(model, cost, "noimage")
                return False
            raw = base64.b64decode(img)
        out_path.write_bytes(raw)
        _cf_log(model, cost, "ok")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"    cloudflare {model} failed: {str(e)[:120]}")
        _cf_log(model, cost, str(getattr(e, "code", "err")))
        return False


_SCENE_ROOMS = (
    ("under sink|under-sink", "the open cabinet under a kitchen sink, neatly empty"),
    ("desk|lamp|office|monitor", "a bright home office desk by a window"),
    ("shoe|entry|coat|key holder", "a tidy entryway with a bench and hooks"),
    ("garage|tool", "a clean, organized garage wall"),
    ("bath|towel|shower", "a calm, bright modern bathroom"),
    ("closet|hanger|wardrobe", "a tidy walk-in closet with light wood shelves"),
    ("pantry", "a bright pantry with open shelves"),
    ("bed|sheet|pillow|blanket|bedroom", "a serene, softly lit modern bedroom"),
    ("kitchen|cabinet|counter|drawer|liner", "a bright, uncluttered modern kitchen"),
    ("laundry", "a clean, bright laundry room"),
    ("patio|porch|outdoor", "a sunny front porch with plants"),
    ("gift", "a cosy living room corner with soft window light"),
)


def flux_scene(context: str, out_path: Path, seed: int = 0) -> bool:
    """An AI image of a ROOM, never of the product (marketing dept, 2026-10-18).

    A generated "product in a room" image implies we are showing the real item, and
    FLUX has never seen the SKU, so a product render can misrepresent it. A generic
    space for the product's room is honest scene-setting. No people at all, no text.
    """
    room = next((r for pat, r in _SCENE_ROOMS if re.search(pat, context or "", re.I)),
                "a bright, uncluttered modern home interior")
    # Vary the look (Ian, 2026-11-03: every pin was the same bright, empty white room).
    import random as _r
    style = _r.choice(["warm Scandinavian", "modern farmhouse", "boho with rattan and plants",
                       "mid-century modern", "coastal, soft blues and linen",
                       "moody, deep green walls and brass", "cozy cottage", "warm minimalist, oak and cream"])
    light = _r.choice(["soft morning light", "golden late-afternoon sun", "warm evening lamp light",
                       "bright overcast daylight"])
    lived = _r.choice(["a folded throw and a stack of books", "a plant and a woven basket",
                       "a mug on a tray", "linen textures and a small vase of stems",
                       "a few framed prints"])
    full = (f"Interior photograph of {room}, {style} style, {light}, lived-in with {lived}. "
            "Empty of people, no person, no hands, no faces. No products in the foreground. "
            "Realistic materials, photorealistic, natural composition, eye-level angle. "
            "No text, no lettering, no numbers, no logos, no signs, no screens, no watermark")
    if not cf_flux(full, seed, out_path):
        return False
    ok, reason = _ai_image_usable(out_path)
    if not ok and reason.startswith("too small"):
        try:
            ok = min(Image.open(out_path).size) >= 1000
        except Exception:
            ok = False
    print(f"    flux scene {'accepted' if ok else 'REJECTED — ' + reason} ({room})")
    return ok


def flux_image(prompt: str, product: str, out_path: Path, seed: int) -> bool:
    """Generate a product image with FLUX.1-schnell on HuggingFace.

    Pollinations caps output at ~576x1024 no matter what you ask for (verified:
    requesting 1080x1920 returns 576x1024, 38KB), and upscaling that into a 1080x1920
    reel is exactly what reads as "AI slop". FLUX.1-schnell returns a true 1072x1920
    and looks like product photography.

    The display/branding is deliberately prompted OFF. Diffusion models cannot spell,
    so any screen or label they render comes out as confident gibberish - the 8/27
    reel shipped a scale face reading "DEON". A powered-down display is both cleaner
    and honest, since we do not know what this unit shows.
    """
    pos, neg = _attr_clauses(product)
    full = (
        f"Editorial product photograph. {prompt}. {product}. "
        + (", ".join(pos) + ". " if pos else "")
        # Only mention a screen when the product HAS one: telling FLUX "any display is off"
        # made it ADD blank TVs and tablets to pins for wall hooks and bins (2026-10-18).
        + ("Any display or screen is switched off and dark. "
           if re.search(r"scale|display|screen|clock|timer|thermometer", product, re.I) else "")
        + "Shot on a full-frame "
        "camera at f/2.8, soft diffused natural window light, realistic materials and "
        "true-to-life texture, subtle contact shadows, clean uncluttered composition, "
        "generous negative space, photorealistic, high detail. "
        "No text, no lettering, no numbers, no logos, no branding, no watermark"
        + ((". Avoid: " + ", ".join(neg)) if neg else "")
    )
    # Cloudflare Workers AI first (added 2026-10-18): the same FLUX.1-schnell model, free
    # for ~57 1024px images/day, and it does not run out like the HF ZeroGPU Space did
    # ("You have exceeded your free ZeroGPU quota" nearly every day since September).
    if cf_flux(full, seed, out_path):
        ok, reason = _ai_image_usable(out_path)
        # Cloudflare returns 1024x1024. That is plenty for a pin's ~900px photo card (and
        # reels now use real video), so the reel-frame size floor does not apply here.
        if not ok and reason.startswith("too small"):
            try:
                ok = min(Image.open(out_path).size) >= 1000
            except Exception:
                ok = False
        if ok:
            print(f"    flux image accepted via Cloudflare (seed={seed})")
            return True
        print(f"    cloudflare flux image REJECTED — {reason}")
    if not HF_TOKEN:
        print("    ::warning:: HF_TOKEN unset — high-quality AI images unavailable")
        return False
    try:
        from gradio_client import Client
    except ImportError:
        print("    gradio_client not installed — skipping FLUX")
        return False
    try:
        c = Client("black-forest-labs/FLUX.1-schnell", token=HF_TOKEN)
        r = c.predict(prompt=full, seed=seed, randomize_seed=False,
                      width=1080, height=1920, num_inference_steps=4,
                      api_name="/infer")
        src = r[0] if isinstance(r, (list, tuple)) else r
        shutil.copy(src, out_path)
    except Exception as e:
        print(f"    flux failed: {str(e)[:120]}")
        return False

    ok, reason = _ai_image_usable(out_path)
    if not ok:
        print(f"    flux image REJECTED — {reason}")
        return False
    print(f"    flux image accepted (seed={seed})")
    return True


def pollinations_url(prompt: str, product: str = "", seed: int | None = None) -> str:
    """Pollinations FLUX endpoint — free, no auth.

    Prompted for a photograph, not an illustration, and pinned to the attributes the
    product name actually states. Text rendering is the single biggest tell that an
    image is generated (the 8/27 reel shipped a scale face reading "DEON"), so text
    is pushed hard into the negative prompt AND checked for afterwards in
    _ai_image_usable(); prompting alone does not reliably suppress it.
    """
    pos, neg = _attr_clauses(product)
    subject = f"{prompt}. {product}" if product else prompt
    styled = (
        f"{subject}. " + (", ".join(pos) + ". " if pos else "") +
        "editorial product photograph, shot on a full-frame camera at f/2.8, "
        "soft diffused natural window light, realistic materials and true-to-life "
        "textures, subtle shadows, shallow depth of field, clean uncluttered "
        "composition, photorealistic, high detail"
    )
    negative = (
        "text, letters, words, lettering, numbers, typography, logo, watermark, "
        "signature, label, brand name, caption, ui, interface, "
        "illustration, drawing, painting, render, 3d render, cgi, cartoon, anime, "
        "distorted, deformed, warped, extra fingers, malformed hands, "
        "oversaturated, plastic-looking, uncanny, blurry, low quality"
        + ((", " + ", ".join(neg)) if neg else "")
    )
    enc = parse.quote(styled)
    nenc = parse.quote(negative)
    url = (
        f"https://image.pollinations.ai/prompt/{enc}"
        f"?width={WIDTH}&height={HEIGHT}&model=flux&nologo=true&enhance=false"
        f"&negative_prompt={nenc}"
    )
    if seed is not None:
        url += f"&seed={seed}"
    return url


def _ai_image_usable(path: Path) -> tuple:
    """Reject the two failure modes that make a generated image look generated.

    1. Rendered text. Diffusion models produce confident-looking gibberish on product
       faces and packaging — "DEON" on a scale — and nothing says "AI" faster.
    2. Mush. A low-detail frame that is soft everywhere reads as a bad render.

    Returns (ok, reason).
    """
    try:
        import numpy as np
        from PIL import Image as _I
        img = _I.open(path)
        # Resolution, not sharpness. Measured: the rejected AI image scored 148 on
        # variance-of-Laplacian while a good real photo scored 60 - small images have
        # higher per-pixel detail and real photos have shallow depth of field, so the
        # sharpness test ranked the fake ABOVE the real one. What actually separates
        # them is whether the frame is natively big enough for a 1080x1920 reel.
        if img.width < 900 or img.height < 1500:
            return False, f"too small for a reel ({img.width}x{img.height})"
        g = np.asarray(img.convert("L")).astype("float32")
        # Variance of the Laplacian: the standard sharpness proxy.
        lap = (g[:-2, 1:-1] + g[2:, 1:-1] + g[1:-1, :-2] + g[1:-1, 2:]
               - 4.0 * g[1:-1, 1:-1])
        sharpness = float(lap.var())
        if sharpness < 8.0:      # only catches a truly flat/failed render
            return False, f"flat render (sharpness {sharpness:.0f})"
    except Exception as e:
        print(f"    [ai-check] sharpness check unavailable: {e}")

    try:
        import pytesseract
        from PIL import Image as _I, ImageOps

        # A single OCR pass on the raw image is not enough. FLUX renders display
        # glyphs as faint low-contrast grey on dark, and tesseract read a scale face
        # showing "29.27 / sotco" as nothing at all. Screen several normalisations -
        # upscaled, auto-contrasted, and inverted - and take the worst case, because
        # any of them finding letters means a viewer will see them too.
        base = _I.open(path).convert("L")
        big = base.resize((base.width * 2, base.height * 2), _I.LANCZOS)
        variants = [big, ImageOps.autocontrast(big, cutoff=2)]

        # Count only what tesseract is CONFIDENT is a word. Raw character counts with
        # --psm 11 flagged a genuine Pexels photograph as full of text (grout lines and
        # skin texture read as glyphs), which would have rejected every image and
        # defeated the point. Confidence plus a length floor separates a rendered
        # display readout from image noise.
        worst, sample = 0, ""
        for v in variants:
            data = pytesseract.image_to_data(
                v, config="--psm 11", output_type=pytesseract.Output.DICT)
            words = []
            for txt, conf in zip(data.get("text", []), data.get("conf", [])):
                try:
                    conf = float(conf)
                except (TypeError, ValueError):
                    continue
                token = "".join(c for c in (txt or "") if c.isalnum())
                if conf >= 65 and len(token) >= 3:
                    words.append(token)
            if len(words) > worst:
                worst, sample = len(words), " ".join(words)
        if worst >= 1:
            return False, f"rendered text detected ({sample[:24]!r})"
    except Exception as e:
        print(f"    ::warning:: OCR unavailable, cannot screen for fake text: {e}")

    return True, "ok"


def fetch_scene_bg(prompt: str, out_path: Path, product: str = "",
                   pick: int = 0, hero: bool = False) -> bool:
    """Try Pexels real photo first; fall back to Pollinations AI on miss.

    Returns False only if both sources fail across all retries — caller then
    uses fallback_bg() branded gradient so a render never crashes.
    """
    # Two sources, each doing what it is good at (Ian, 2026-08-29):
    #   hero frames  -> FLUX, a clean studio-style shot of the product category
    #   context frames -> Pexels, a real photograph of a real room
    # A generator has never seen this SKU, so a hero frame is a photoreal image of the
    # CATEGORY used as scene imagery - we never assert it is a photo of the item, and
    # every factual claim stays tied to the listing.
    # FLUX for EVERY scene now, not just the hero.
    #
    # Pulled frames from the live reel published 2026-09-08 (a reel about COTTON
    # WASHCLOTHS) and found: frame 1 was a running faucet, frame 12 was a woman
    # apparently nude in a bathtub. No towel in either. Pexels was answering the
    # bathroom scene, and on bath/shower terms it returns bathing people — which is
    # both off-product and off-brand for a home-organization account.
    #
    # A FLUX render of the product on a clean background cannot do that: the prompt
    # asks for the object, and people are not in it.
    if flux_image(prompt, product, out_path, seed=9000 + pick * 131):
        return True

    if fetch_pexels_photo(prompt, out_path, product, pick):
        return True

    if os.environ.get("GHP_ALLOW_AI_IMAGES", "1").strip().lower() in ("0", "false", "no"):
        print("    no Pexels match — branded card (AI disabled)")
        return False

    # Pollinations last: free and unauthenticated, but capped at ~576x1024, so it only
    # runs when both better sources are unavailable.
    for attempt in range(2):
        seed = 10_000 + pick * 97 + attempt * 13
        url = pollinations_url(prompt, product, seed=seed)
        req = request.Request(url, headers={
            "User-Agent": "GoldenHomeProject/1.0 (+https://goldenhomeproject.com)"})
        try:
            with request.urlopen(req, timeout=90) as r:
                data = r.read()
            if len(data) < 5000:
                raise ValueError(f"response too small ({len(data)} bytes)")
            out_path.write_bytes(data)
        except Exception as e:
            print(f"    pollinations attempt {attempt + 1} failed: {e}")
            continue
        ok, reason = _ai_image_usable(out_path)
        if ok:
            print(f"    pollinations image accepted (seed={seed})")
            return True
        print(f"    pollinations image REJECTED — {reason}")
    print("    no usable image from any source — branded card")
    return False


def fallback_bg(out_path: Path):
    """If Pollinations fails, render a GHP-branded gradient fallback."""
    img = Image.new("RGB", (WIDTH, HEIGHT), (15, 15, 25))
    draw = ImageDraw.Draw(img)
    for y in range(HEIGHT):
        t = y / HEIGHT
        r = int(15 + 10 * (1 - t))
        g = int(15 + 8 * (1 - t))
        b = int(25 + 20 * (1 - t))
        draw.line([(0, y), (WIDTH, y)], fill=(r, g, b))
    img.save(out_path, "JPEG", quality=90)


# ---------------------------------------------------------------- reel text styles
# Ian, 2026-11-03: the reels all looked the same. One style per reel, so a reel stays
# coherent while consecutive days look different. Set by produce_reel().
REEL_STYLES = ("box", "caption_top", "lower_third", "big_number", "label_pill")
FORMAT_STYLE = {"countdown": "big_number", "checklist": "big_number", "versus": "label_pill",
                "mistake": "label_pill", "pov": "caption_top", "problem_fix": None}
REEL_STYLE = {"name": "box", "n": 1, "total": 5, "label": ""}
CREAM_RGB, INK_RGB = (250, 246, 238), (34, 32, 29)


def pick_reel_style(script: dict, stem: str) -> str:
    style = FORMAT_STYLE.get(str(script.get("reel_format") or ""))
    if style:
        return style
    # No format (older scripts): rotate by the reel's date + sequence so days differ.
    digits = "".join(ch for ch in stem if ch.isdigit())
    plain = ("box", "caption_top", "lower_third")
    return plain[int(digits[-6:] or 0) % len(plain)]


def _wrap_lines(text: str, font, max_w: int) -> list[str]:
    lines, cur = [], ""
    for w in text.split():
        t = f"{cur} {w}".strip()
        if font.getlength(t) <= max_w:
            cur = t
        else:
            if cur:
                lines.append(cur)
            cur = w
    return lines + ([cur] if cur else [])


def _fit_text(text: str, sizes, max_w: int, max_lines: int):
    for size in sizes:
        f = find_font(size)
        lines = _wrap_lines(text, f, max_w)
        if len(lines) <= max_lines and all(f.getlength(l) <= max_w for l in lines):
            return f, lines, size
    return f, lines[:max_lines], size


def styled_overlay(text: str, out_path: Path) -> bool:
    """Draw the current reel style onto a transparent PNG. False = use the classic box."""
    st = REEL_STYLE["name"]
    if st == "box":
        return False
    img = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    n, total = REEL_STYLE["n"], REEL_STYLE["total"]
    text = (text or "").strip()

    if st == "caption_top":
        f, lines, size = _fit_text(text, range(96, 50, -6), WIDTH - 160, 4)
        y = SAFE_TOP + 140
        for ln in lines:
            w = f.getlength(ln)
            d.text(((WIDTH - w) // 2, y), ln, font=f, fill=TEXT_COLOR,
                   stroke_width=8, stroke_fill=(0, 0, 0))
            y += int(size * 1.18)

    elif st == "lower_third":
        f, lines, size = _fit_text(text, range(76, 44, -4), WIDTH - 260, 3)
        lh = int(size * 1.2)
        h = lh * len(lines) + 70
        y1 = HEIGHT - SAFE_BOTTOM - 60
        y0 = y1 - h
        d.rounded_rectangle([60, y0, WIDTH - 60, y1], radius=24, fill=CREAM_RGB + (240,))
        d.rectangle([60, y0 + 24, 72, y1 - 24], fill=ACCENT_COLOR + (255,))
        y = y0 + 35
        for ln in lines:
            d.text((110, y), ln, font=f, fill=INK_RGB)
            y += lh

    elif st == "big_number":
        if 1 < n < total:                       # the middle scenes count down 3, 2, 1
            num = str(total - n)
            nf = find_font(300)
            d.text((90, SAFE_TOP + 40), num, font=nf, fill=ACCENT_COLOR,
                   stroke_width=10, stroke_fill=(0, 0, 0))
        f, lines, size = _fit_text(text, range(84, 46, -6), WIDTH - 180, 4)
        y = int(HEIGHT * 0.55)
        for ln in lines:
            d.text((90, y), ln, font=f, fill=TEXT_COLOR, stroke_width=7, stroke_fill=(0, 0, 0))
            y += int(size * 1.18)

    elif st == "label_pill":
        label = REEL_STYLE.get("label") or ""
        y = SAFE_TOP + 120
        if label:
            lf = find_font(44)
            lw = lf.getlength(label.upper())
            d.rounded_rectangle([(WIDTH - lw) // 2 - 34, y, (WIDTH + lw) // 2 + 34, y + 84],
                                radius=42, fill=ACCENT_COLOR + (255,))
            d.text(((WIDTH - lw) // 2, y + 16), label.upper(), font=lf, fill=INK_RGB)
            y += 130
        f, lines, size = _fit_text(text, range(88, 48, -6), WIDTH - 200, 4)
        lh = int(size * 1.2)
        box = [70, y, WIDTH - 70, y + lh * len(lines) + 60]
        d.rounded_rectangle(box, radius=26, fill=(255, 255, 255, 230))
        yy = y + 30
        for ln in lines:
            d.text(((WIDTH - f.getlength(ln)) // 2, yy), ln, font=f, fill=INK_RGB)
            yy += lh
    else:
        return False

    hf = find_font(34)
    d.text((48, HEIGHT - SAFE_BOTTOM + 24), "@golden_home_project", fill=ACCENT_COLOR, font=hf)
    img.save(out_path, "PNG")
    return True


def compose_scene_frame(bg_path: Path | None, on_screen_text: str, out_path: Path,
                        accent: bool = False):
    """Open background, darken bottom third, overlay readable typography.
    bg_path=None renders the SAME text treatment on a transparent PNG, to lay over video."""
    transparent = bg_path is None
    if transparent and styled_overlay(on_screen_text, out_path):
        return
    mode = "RGBA" if transparent else "RGB"
    img = (Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0)) if transparent
           else Image.open(bg_path).convert("RGB"))
    if img.size != (WIDTH, HEIGHT):
        img = img.resize((WIDTH, HEIGHT), Image.LANCZOS)

    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    for y in range(int(HEIGHT * 0.45), HEIGHT):
        alpha = int(220 * ((y - HEIGHT * 0.45) / (HEIGHT * 0.55)))
        odraw.line([(0, y), (WIDTH, y)], fill=(0, 0, 0, min(alpha, 200)))

    odraw.rectangle([(0, 0), (WIDTH, 10)], fill=ACCENT_COLOR + (255,))
    odraw.rectangle([(0, HEIGHT - 10), (WIDTH, HEIGHT)], fill=ACCENT_COLOR + (255,))

    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert(mode)
    draw = ImageDraw.Draw(img)

    text = (on_screen_text or "").strip()
    if text:
        # Shrink to fit rather than trusting one hard-coded size. The runner has
        # different fonts installed than the Pi (Inter/Open Sans vs Liberation) and
        # the same string measures ~20% wider there, so a 120px line that fit locally
        # ran off the right edge of a published frame. Margins also have to leave room
        # for the scrim padding, which the old WIDTH-120 did not.
        words = text.upper().split() if accent else text.split()
        max_width = WIDTH - 260

        def split_long(word, font):
            """Break a word that cannot fit on its own line at any size."""
            if font.getlength(word) <= max_width:
                return [word]
            out, cur = [], ""
            for ch in word:
                if font.getlength(cur + ch) > max_width and cur:
                    out.append(cur)
                    cur = ch
                else:
                    cur += ch
            if cur:
                out.append(cur)
            return out

        def wrap(font):
            lines, cur = [], ""
            for raw in words:
              for w in split_long(raw, font):
                trial = f"{cur} {w}".strip()
                if font.getlength(trial) <= max_width:
                    cur = trial
                else:
                    if cur:
                        lines.append(cur)
                    cur = w
            if cur:
                lines.append(cur)
            return lines

        for font_size in range(120 if accent else 92, 46, -6):
            font = find_font(font_size)
            lines = wrap(font)
            # Also reject a single word too long to wrap - shrink until it fits.
            if lines and max(font.getlength(l) for l in lines) <= max_width:
                break

        line_h = int(font_size * 1.2)
        total_h = line_h * len(lines)
        # Instagram overlays its caption, audio strip and action buttons across the
        # bottom ~300px and the top ~130px of a Reel. Text centred at 0.62*H drifted
        # into that zone on 3-line copy. Anchor the block inside the safe band.
        y0 = int(HEIGHT * 0.60) - total_h // 2
        y0 = max(SAFE_TOP + 40, min(y0, HEIGHT - SAFE_BOTTOM - total_h - 40))

        # A drop shadow alone is not enough over a bright or busy photo - the first
        # frame of the 8/27 reel put gold text across a pale scale and the stat was
        # barely readable. Lay a soft dark panel behind the block instead.
        pad_x, pad_y = 46, 34
        widest = max(font.getlength(l) for l in lines)
        box = [(WIDTH - widest) // 2 - pad_x, y0 - pad_y,
               (WIDTH + widest) // 2 + pad_x, y0 + total_h + pad_y]
        scrim = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
        ImageDraw.Draw(scrim).rounded_rectangle(box, radius=28, fill=(0, 0, 0, 150))
        img = Image.alpha_composite(img.convert("RGBA"), scrim).convert(mode)
        draw = ImageDraw.Draw(img)

        for i, line in enumerate(lines):
            w = font.getlength(line)
            x = int((WIDTH - w) // 2)
            y = y0 + i * line_h
            # Drop shadow for legibility over any background
            draw.text((x + 4, y + 4), line, fill=SHADOW_COLOR, font=font)
            color = ACCENT_COLOR if accent else TEXT_COLOR
            draw.text((x, y), line, fill=color, font=font)

    # The handle sat at HEIGHT-70 and was clipped by the frame edge - visibly cut in
    # half on the published 8/27 reel, and under Instagram's own UI besides.
    wfont = find_font(34)
    draw.text((48, HEIGHT - SAFE_BOTTOM + 24), "@golden_home_project",
              fill=ACCENT_COLOR, font=wfont)

    if transparent:
        img.save(out_path, "PNG")
    else:
        img.save(out_path, "JPEG", quality=92, optimize=True)


async def render_voiceover(text: str, out_path: Path):
    """Use en-US-AvaNeural (English-LOCKED), NOT AvaMultilingualNeural.
    The multilingual model drifts into non-English phonetics on brand names and
    abbreviations (e.g. 'Govee', 'Eli & Elm', 'lbs'), producing audible Spanish/
    Italian-sounding fragments mid-voiceover (caught 2026-06-04 on a live reel).
    AvaNeural is the same Ava speaker, English only — keep it locked."""
    import edge_tts
    communicate = edge_tts.Communicate(
        text, "en-US-AvaNeural", rate="+5%", pitch="+0Hz"
    )
    await communicate.save(str(out_path))


# Eight camera moves instead of one. Every reel we have made used the same centred
# Ken Burns zoom on every scene, so a 5-scene reel read as the same shot five times and
# consecutive days were indistinguishable. Variety is the cheapest thing we can add to
# perceived production value.
#
# zoompan drives the crop window: z is zoom, x/y are the window's top-left in the scaled
# input, and `on` is the output frame index. Holding z constant while animating x or y
# gives a true PAN; animating z with a fixed corner gives a directional PUSH.
CENTER_X = "iw/2-(iw/zoom/2)"
CENTER_Y = "ih/2-(ih/zoom/2)"


def _motions(frames: int) -> list:
    """(name, z, x, y) — ordered; callers pick by index so a reel varies scene to scene."""
    n = max(frames - 1, 1)
    return [
        ("zoom_in",     "min(zoom+0.0015,1.15)", CENTER_X, CENTER_Y),
        ("pan_right",   "1.12", f"(iw-iw/zoom)*on/{n}", CENTER_Y),
        ("zoom_out",    "if(lte(zoom,1.0),1.15,max(1.001,zoom-0.0015))", CENTER_X, CENTER_Y),
        ("pan_down",    "1.12", CENTER_X, f"(ih-ih/zoom)*on/{n}"),
        ("push_corner", "min(zoom+0.0018,1.18)", "0", "0"),
        ("pan_left",    "1.12", f"(iw-iw/zoom)*(1-on/{n})", CENTER_Y),
        ("drift",       "1.05", f"(iw-iw/zoom)*(0.35+0.3*on/{n})", CENTER_Y),
        ("pan_up",      "1.12", CENTER_X, f"(ih-ih/zoom)*(1-on/{n})"),
    ]


def ffmpeg_kenburns_scene(frame_path: Path, duration: float, out_path: Path,
                          zoom_in: bool = True, motion: int | None = None):
    """Animate a still into a clip. `motion` selects from _motions(); None keeps the
    old zoom-in/zoom-out behaviour so existing callers are unaffected."""
    frames = max(int(duration * 30), 30)
    moves = _motions(frames)
    if motion is None:
        name, z_expr, x_expr, y_expr = moves[0] if zoom_in else moves[2]
    else:
        name, z_expr, x_expr, y_expr = moves[motion % len(moves)]
    print(f"    motion: {name}")
    vf = (
        f"scale=2160:3840,"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}'"
        f":d={frames}:s={WIDTH}x{HEIGHT}:fps=30"
    )
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-loop", "1", "-i", str(frame_path),
        "-vf", vf,
        "-t", f"{duration}",
        "-c:v", "libx264", "-preset", "medium", "-crf", "22",
        "-pix_fmt", "yuv420p",
        str(out_path),
    ]
    subprocess.run(cmd, check=True)


# ---------------------------------------------------------------- scenes, v2
# 2026-10-16, Ian: "the previous ken burns image posts were not good, stop doing them".
# A scene is now REAL MOTION: an HD Pexels video clip (free commercial licence) that
# Claude has looked at (3 frames: shows the scene, no faces, appealing), with the
# caption laid over it. If no clip passes, the whole reel is held (2026-12-22): the cream
# text card that used to fill the gap was opening reels, and Ian called it drab.
CARD_BG = (18, 18, 18)


def scene_queries(scenes: list, product: str) -> dict:
    """One Claude call: 2 stock-video searches per scene, in the vocabulary stock sites use.
    The product-name ladder sent every scene of a reel to the same 'mattress protector fits'
    search and re-checked the same four clips five times (test, 2026-10-16)."""
    try:
        from _claude_api import call_claude_json
        listing = "\n".join(f"{s.get('n', i + 1)}: {s.get('visual_prompt', '')}"
                            for i, s in enumerate(scenes))
        # Ask for what stock footage HAS: the object or the room, not a micro-action.
        # "hand squeezing limp pillow" returned grapefruit and hot dogs; 4 of 6 scenes in
        # reel-2026-10-18-003 fell back to text cards (2026-10-19).
        got = call_claude_json(
            "Write two short Pexels VIDEO search queries (2-4 words, everyday stock-footage "
            f"vocabulary, no brand names) for each scene of a home-products reel about: {product}."
            " Describe the OBJECT or the ROOM as it commonly appears in stock video (e.g. "
            "'sofa throw pillows', 'made bed white sheets', 'kitchen drawer organized'), never "
            "a specific hand action, a person, or a before/after. Also give key \"0\": two "
            "broad queries for the room this product lives in (e.g. 'cozy living room sofa')."
            f"\n{listing}\nReply ONLY with JSON mapping scene number to a list of two queries.",
            max_turns=2, timeout=120) or {}
        return {int(k): v for k, v in got.items() if isinstance(v, list)}
    except Exception as e:  # noqa: BLE001
        print(f"    scene queries unavailable ({e})")
        return {}


_SEEN_THIS_REEL: set = set()


def _judge_scene(vp, sheet: Path, visual: str) -> dict:
    """Does the clip fit this MOMENT (room / action), appealing, no faces? A scene shows a
    situation, so unlike a product pin it need not show the exact item."""
    prompt = (f"Read the image file {sheet}: three frames (start, middle, end) of a stock clip "
              f"for this scene of a home-products reel: {visual}\nReply ONLY with JSON: "
              "{\"fits\": true/false — shows the same KIND of object or room as the scene (a bed being made, a nightstand, a kitchen cabinet) in all three frames. Camera angle, lighting, decor style and the exact action do NOT matter; a clip of a different object or an unrelated place does not fit. "
              "frames, \"face_visible\": true/false, \"score\": 1-10 appeal as an Instagram "
              "home reel shot, \"note\": \"<10 words>\"}")
    try:
        from _claude_api import _load_token_file
        _load_token_file()
    except Exception:
        pass
    try:
        out = subprocess.run(["claude", "-p", "--allowedTools", "Read", "--max-turns", "3"],
                             input=prompt, capture_output=True, text=True, timeout=150).stdout
        m = re.search(r"\{.*\}", out, re.S)
        return json.loads(m.group()) if m else {}
    except Exception as e:  # noqa: BLE001
        return {"note": f"check failed: {e}"}


def scene_video_clip(visual: str, product: str, on_text: str, accent: bool,
                     duration: float, out_path: Path, work_dir: Path,
                     queries: list | None = None, room: list | None = None) -> bool:
    try:
        import video_pin as vp
    except Exception as e:  # noqa: BLE001
        print(f"    video scenes unavailable ({e})")
        return False
    queries = list(dict.fromkeys((queries or []) + _query_ladder(visual, "")[:2]))
    if _clip_pass(vp, queries, visual, on_text, accent, duration, out_path, work_dir):
        return True
    # Broad fallback: a real shot of the product's ROOM beats a text card (2026-10-19).
    if room:
        print("    trying the room fallback")
        return _clip_pass(vp, room, f"a {product or 'home'} setting: {', '.join(room)}",
                          on_text, accent, duration, out_path, work_dir)
    return False


def _clip_pass(vp, queries, visual, on_text, accent, duration, out_path, work_dir) -> bool:
    judged = 0
    for q in queries:
        for v in vp._search(q):
            if judged >= 4:
                return False
            vid = v.get("id")
            if (vid in vp._used() or vid in _SEEN_THIS_REEL
                    or float(v.get("duration") or 0) < duration + 0.6):
                continue
            if vp._slug_words(v) & set(vp.UNSAFE) or not vp._best_file(v):
                continue
            _SEEN_THIS_REEL.add(vid)
            lo = work_dir / f"v{vid}-lo.mp4"
            sheet = work_dir / f"v{vid}-sheet.jpg"
            small = vp._small_file(v)
            if not small or not vp._get(small, lo) or not vp._contact_sheet(lo, duration, sheet):
                continue
            judged += 1
            d = _judge_scene(vp, sheet, visual)
            ok = (d.get("fits") and d.get("face_visible") is False
                  and int(d.get("score") or 0) >= 7)
            print(f"    clip {vid} ({q!r}): {'OK ' + str(d.get('score')) if ok else 'reject'}"
                  f" — {str(d.get('note'))[:60]}")
            if not ok:
                continue
            hd = work_dir / f"v{vid}-hd.mp4"
            if not vp._get(vp._best_file(v), hd):
                continue
            ov = work_dir / f"{out_path.stem}-text.png"
            compose_scene_frame(None, on_text, ov, accent=accent)
            fc = (f"[0:v]scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
                  f"crop={WIDTH}:{HEIGHT},eq=contrast=1.04:brightness=0.02:saturation=1.06,"
                  f"fps=30,setsar=1[v];[v][1:v]overlay=0:0,format=yuv420p")
            r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "0.3", "-t",
                                f"{duration}", "-i", str(hd), "-i", str(ov), "-filter_complex",
                                fc, "-t", f"{duration}", "-an", "-c:v", "libx264", "-preset",
                                "medium", "-crf", "21", str(out_path)], capture_output=True)
            if r.returncode == 0:
                vp._mark_used(vid)
                return True
    return False


def _card_layers(on_text: str, accent: bool, bg_out: Path, text_out: Path):
    """Brand card in the pin system: cream field, kicker, ink headline, gold rule.
    White-on-black cards looked like an error screen (test, 2026-10-16)."""
    from brand import CREAM, INK, GOLD, MUTED, font as bfont
    bg = Image.new("RGB", (WIDTH, HEIGHT), CREAM)
    d = ImageDraw.Draw(bg)
    x0 = 90
    d.rectangle([(x0, SAFE_TOP + 70), (x0 + 22, SAFE_TOP + 92)], fill=GOLD)
    d.text((x0 + 40, SAFE_TOP + 64), "GOLDEN HOME PROJECT", font=bfont(30), fill=MUTED)
    d.text((x0, HEIGHT - SAFE_BOTTOM - 10), "@golden_home_project", font=bfont(32), fill=GOLD)
    bg.save(bg_out)
    layer = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    t = ImageDraw.Draw(layer)
    text = (on_text or "").strip()
    for size in range(124 if accent else 104, 50, -6):
        f = bfont(size)
        words, lines, cur = text.split(), [], ""
        for w in words:
            trial = f"{cur} {w}".strip()
            if f.getlength(trial) <= WIDTH - 2 * x0:
                cur = trial
            else:
                lines.append(cur); cur = w
        if cur:
            lines.append(cur)
        if len(lines) <= 5:
            break
    lh = int(size * 1.12)
    y = int(HEIGHT * 0.5) - (lh * len(lines)) // 2
    for ln in lines:
        t.text((x0, y), ln, font=f, fill=INK + (255,))
        y += lh
    t.rectangle([(x0, y + 30), (x0 + 140, y + 42)], fill=GOLD + (255,))
    layer.save(text_out)


def kinetic_card_scene(on_text: str, accent: bool, duration: float, out_path: Path,
                       work_dir: Path):
    """Brand card with the headline fading and rising into place."""
    bg = work_dir / f"{out_path.stem}-cardbg.png"
    ov = work_dir / f"{out_path.stem}-text.png"
    _card_layers(on_text, accent, bg, ov)
    fc = (f"[1:v]format=rgba,fade=t=in:st=0:d=0.5:alpha=1[t];"
          f"[0:v][t]overlay=x=0:y='max(0,60-120*t)',format=yuv420p")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-t", f"{duration}",
                    "-i", str(bg), "-loop", "1", "-t", f"{duration}", "-i", str(ov),
                    "-filter_complex", fc, "-t", f"{duration}", "-r", "30", "-c:v", "libx264",
                    "-preset", "medium", "-crf", "21", str(out_path)], check=True)


VENV_PY = Path.home() / ".ghp-engagement" / "venv" / "bin" / "python"


def product_card_scene(script: dict, duration: float, out_path: Path, work_dir: Path) -> bool:
    try:
        return _product_card_scene(script, duration, out_path, work_dir)
    except Exception as e:  # noqa: BLE001 - a failed card falls back to the normal scene
        print(f"    product card failed: {str(e)[:160]}")
        out_path.unlink(missing_ok=True)
        return False


def _product_card_scene(script: dict, duration: float, out_path: Path, work_dir: Path) -> bool:
    """Closing scene: an AI photo OF THE PRODUCT in the editorial 9:16 layout, slow push-in.

    Ian, 2026-11-30: the Canva-quality look on Instagram and YouTube too. Reels were all
    stock footage plus text cards, so the viewer never saw the item being sold. Runs only
    where the Cloudflare key and Playwright exist (the Pi); anywhere else it returns False
    at once and the reel keeps its normal last scene.
    """
    tok, acct = _cf_creds()
    if not (tok and acct) or not VENV_PY.exists():
        return False
    aff = script.get("affiliate_strategy") or {}
    name = str(aff.get("primary_product") or script.get("product_name") or "").strip()
    if not name:
        return False
    try:
        import pinterest_pipeline as pp
    except Exception as e:  # noqa: BLE001
        print(f"    product card: pipeline import failed ({e})")
        return False
    photo = work_dir / "product_photo.jpg"
    card = work_dir / "product_card.png"
    ok, note = pp.product_pin_ai(name, "", photo, allow_dev=False,   # 1280x1280 fills the 9:16 photo area
                                 asin=str(aff.get("amazon_asin") or ""))
    print(f"    product card photo: {'OK' if ok else 'reject'} - {note}")
    if not ok:
        return False
    # The closing card names the product. A raw listing title ("Barossa Design Oeko-tex
    # Certified Shower Curtain Liner...") is not a headline, and the hook names the problem.
    headline = pp._strip_brand(pp._short_name(name, limit=40)).rstrip(".…")
    try:
        h = pp._claude_text(
            "Write ONE short headline (3-7 words) that names this product plainly and says "
            f"what it does, for the closing card of a home video: {name}\nNo brand, no "
            "price, no hype words, no first-person claims. Reply with the headline only.",
            timeout=90).strip().strip('"')
        if 2 < len(h.split()) <= 8 and "$" not in h and not pp.fabrication_match(h):
            headline = h
    except Exception as e:  # noqa: BLE001
        print(f"    product card headline: fallback ({str(e)[:80]})")
    asin = str(aff.get("amazon_asin") or "")
    # "Best-Seller" only while it is on a chart we scanned this week (scripts render up to
    # 7 days after they are written).
    on_chart = bool(asin) and any(it.get("asin") == asin for it in pp.chart_now(max_age_days=7))
    sub = "Amazon Best-Seller · Link in bio" if on_chart else "Link in bio"
    # 2026-12-02 (Ian: "mix it up ... you are able to create images and videos too"): the
    # closing card is now an ANIMATED design (studio.py motion: headline slides in, the
    # product pops/floats, chip and brand follow), rotating through 4 looks so consecutive
    # reels end differently. The static editorial card below stays as the fallback.
    try:
        d = max(duration, 2.5)
        r = subprocess.run([str(VENV_PY), str(ROOT / "automation" / "studio.py"), str(photo),
                            str(out_path), headline, sub, "--fmt", "story", "--motion",
                            "--dur", f"{d:.2f}", "--vary", "reel_card", "--key", asin or headline],
                           capture_output=True, text=True, timeout=420)
        print(f"    closing scene: {(r.stdout.strip().splitlines() or ['?'])[-2:]}")
        if r.returncode == 0 and out_path.exists():
            return True
    except Exception as e:  # noqa: BLE001
        print(f"    animated card failed, using the still card: {str(e)[:120]}")
    out_path.unlink(missing_ok=True)
    try:
        r = subprocess.run([str(VENV_PY), str(ROOT / "automation" / "editorial_pin.py"),
                            str(photo), str(card), headline, sub, "", "story"],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0 or not card.exists():
            print(f"    product card render failed: {(r.stdout + r.stderr)[-160:]}")
            return False
        d = max(duration, 2.5)
        # 4% push-in over the scene; scaled per frame from a 2x source so it stays sharp
        vf = (f"scale=2160:3840,scale=w='trunc(1080*(1+0.04*t/{d:.2f})/2)*2':h=-2:eval=frame,"
              f"crop=1080:1920,format=yuv420p")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-t", f"{d}",
                        "-i", str(card), "-vf", vf, "-t", f"{d}", "-r", "30", "-c:v", "libx264",
                        "-preset", "medium", "-crf", "19", str(out_path)], check=True, timeout=300)
    except Exception as e:  # noqa: BLE001 - never cost the reel its normal last scene
        print(f"    product card failed: {str(e)[:160]}")
        out_path.unlink(missing_ok=True)
        return False
    return out_path.exists()


def pick_music_bed(script: dict) -> Path | None:
    """Pick a music bed based on script content mood. Returns None if none found."""
    if not MUSIC_DIR.exists():
        return None
    haystack = " ".join([
        script.get("hook", ""),
        script.get("caption", ""),
        (script.get("affiliate_strategy") or {}).get("primary_product", ""),
    ]).lower()
    for filename, keywords in MUSIC_MOOD_KEYWORDS.items():
        if any(k in haystack for k in keywords):
            p = MUSIC_DIR / filename
            if p.exists():
                return p
    default = MUSIC_DIR / MUSIC_DEFAULT
    return default if default.exists() else None


# Scene-to-scene TRANSITIONS. Until now clips were joined with the concat demuxer,
# which is a hard cut every time — the single most "made by a script" thing about our
# reels. xfade gives real transitions, and varying them per reel keeps consecutive days
# from looking identical.
#
# xfade shortens total video by (duration x number of transitions), which would let
# -shortest truncate the voiceover. tpad clones the final frame to put that time back.
# Vetted by rendering the midpoint of all 32 xfade transitions to a contact sheet and
# looking at every one. Rejected, with reasons: dissolve (random-pixel static),
# pixelize (mosaic, reads as censorship), distance + hlslice (posterised / glitchy
# slices), circlecrop, rectcrop, zoomin (midpoint is a black frame), fadegrays and
# fadeblack (muddy/dark — wrong for a bright home brand). These 16 are what is left.
# Ordered so the stride below lands on a different family each seam.
XFADES = ["fade", "slideleft", "smoothup", "wiperight",
          "circleopen", "slideup", "smoothleft", "diagtl",
          "hblur", "wipeleft", "slideright", "radial",
          "smoothright", "coverleft", "diagbr", "fadewhite"]
XFADE_D = 0.35


def _probe_duration(path: Path) -> float:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True)
    try:
        return float((r.stdout or "0").strip())
    except ValueError:
        return 0.0


def build_xfade_chain(clip_paths: list, seed: int = 0):
    """(filter_complex_video, final_label, pad_seconds) for an xfade chain.

    Returns ("", "", 0.0) for a single clip — nothing to transition between.
    """
    n = len(clip_paths)
    if n < 2:
        return "", "", 0.0
    durs = [_probe_duration(p) for p in clip_paths]
    if any(d <= 0 for d in durs):
        return "", "", 0.0

    parts, prev, offset = [], "0:v", 0.0
    for i in range(1, n):
        kind = XFADES[(seed + i * 5) % len(XFADES)]
        offset += durs[i - 1] - XFADE_D
        label = f"vx{i}"
        parts.append(
            f"[{prev}][{i}:v]xfade=transition={kind}:duration={XFADE_D}"
            f":offset={offset:.3f}[{label}]")
        prev = label
    pad = XFADE_D * (n - 1)
    # Hold the last frame to restore the time xfade consumed, then a light grade so
    # every scene shares one look instead of inheriting whatever the stock photo had.
    # No vignette: at PI/5 and even PI/9 it rims the frame in visible black, which is
    # the opposite of the bright, airy look this niche rewards.
    parts.append(
        f"[{prev}]tpad=stop_mode=clone:stop_duration={pad:.3f},"
        f"eq=saturation=1.06:contrast=1.04[vout]")
    return ";".join(parts), "vout", pad


def ffmpeg_concat_with_audio(clip_paths: list[Path], audio_path: Path,
                             out_path: Path, music_path: Path | None = None):
    """Join per-scene MP4s with transitions, mix voiceover + optional music bed."""
    vchain, vlabel, _pad = build_xfade_chain(clip_paths, seed=len(out_path.stem))
    if vchain:
        inputs = []
        for c in clip_paths:
            inputs += ["-i", str(c)]
        n = len(clip_paths)
        voice_i, music_i = n, n + 1
        if music_path and music_path.exists():
            afilter = (
                f"[{music_i}:a]volume={MUSIC_GAIN},afade=t=in:st=0:d=0.3,"
                f"afade=t=out:st=25:d=1.5[mbed];"
                f"[{voice_i}:a][mbed]amix=inputs=2:duration=first:"
                f"dropout_transition=0:normalize=0,alimiter=limit=0.95[aout]")
            extra = ["-stream_loop", "-1", "-i", str(music_path)]
            amap = "[aout]"
        else:
            afilter, extra, amap = "", [], f"{voice_i}:a"
        fc = vchain + (";" + afilter if afilter else "")
        cmd = (["ffmpeg", "-y", "-loglevel", "error"] + inputs
               + ["-i", str(audio_path)] + extra
               + ["-filter_complex", fc,
                  "-map", f"[{vlabel}]", "-map", amap,
                  "-c:v", "libx264", "-preset", "medium", "-crf", "22",
                  "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
                  "-shortest", "-movflags", "+faststart", str(out_path)])
        subprocess.run(cmd, check=True)
        print(f"    transitions: {n - 1} xfade(s) + grade")
        return

    concat_list = out_path.parent / f"{out_path.stem}_concat.txt"
    concat_list.write_text(
        "\n".join(f"file '{p.absolute()}'" for p in clip_paths)
    )

    if music_path and music_path.exists():
        # Voice at full volume, music at MUSIC_GAIN, 0.5s fade on music ends.
        filter_complex = (
            f"[2:a]volume={MUSIC_GAIN},afade=t=in:st=0:d=0.3,afade=t=out:st=25:d=1.5[mbed];"
            f"[1:a][mbed]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
            f"alimiter=limit=0.95[aout]"
        )
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(concat_list),
            "-i", str(audio_path),
            "-stream_loop", "-1", "-i", str(music_path),
            "-filter_complex", filter_complex,
            "-map", "0:v", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "22", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k",
            "-shortest",
            "-movflags", "+faststart",
            str(out_path),
        ]
    else:
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(concat_list),
            "-i", str(audio_path),
            "-c:v", "libx264", "-preset", "medium", "-crf", "22", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k",
            "-shortest",
            "-movflags", "+faststart",
            str(out_path),
        ]
    subprocess.run(cmd, check=True)
    concat_list.unlink(missing_ok=True)


class ReelHeld(Exception):
    """Not enough real footage: hold the reel rather than ship a stack of text cards."""


def clean_on_text(t: str) -> str:
    """The card font has no star glyph (rendered '4.6▯'), and exact prices go stale on a
    posted video; GHP shows price bands only."""
    from brand import price_band
    t = re.sub(r"\s*[\u2605\u2B50\u2729\u272A\u272D\u2606]\uFE0F?", " stars", str(t or ""))
    # exact prices only (with cents); "Under $20" is already a band (scrub_prices had the
    # same "Under under" bug, 2026-10-18)
    t = re.sub(r"\$\d[\d,]*\.\d{2}", lambda m: price_band(m.group()).lower(), t)
    return re.sub(r"\s{2,}", " ", t).strip()


def produce_reel(script_path: Path) -> Path | None:
    script = json.loads(script_path.read_text())
    scenes = script.get("scenes", [])
    if not scenes:
        print(f"  {script_path.name}: no scenes, skipping")
        return None

    # What the reel is actually selling — used to steer photo search back to the
    # object when a cinematic scene prompt drifts.
    aff = script.get("affiliate_strategy") or {}
    product_hint = str(aff.get("primary_product") or script.get("product_name") or "")
    for junk in ("(", ")", ",", "-", "/"):
        product_hint = product_hint.replace(junk, " ")

    stem = script_path.stem
    work_dir = REEL_DIR / f"_work_{stem}"
    work_dir.mkdir(exist_ok=True)

    scene_clips = []
    voiceover_full = []

    for i, scene in enumerate(scenes):
        n = scene.get("n", i + 1)
        visual = scene.get("visual_prompt", "").strip()
        on_text = clean_on_text(scene.get("on_screen_text", ""))
        vo = scene.get("voiceover", "").strip()
        duration = float(scene.get("duration_sec", 4))

        bg_path = work_dir / f"bg_{n:02d}.jpg"
        frame_path = work_dir / f"frame_{n:02d}.jpg"
        clip_path = work_dir / f"clip_{n:02d}.mp4"

        print(f"    scene {n}: {visual[:60]}")
        # Real footage first; a clean animated card if nothing good exists. The old
        # still-photo + Ken Burns zoom is retired (Ian, 2026-10-16).
        REEL_STYLE.update(n=n, total=len(scenes), label=str(scene.get("label") or ""))
        if i == 0:
            REEL_STYLE["name"] = pick_reel_style(script, stem)
            print(f"    style: {REEL_STYLE['name']} (format: {script.get('reel_format') or '-'})")
            _SEEN_THIS_REEL.clear()
            sq = scene_queries(scenes, product_hint)
        if i == len(scenes) - 1 and i > 0 and product_card_scene(script, duration, clip_path,
                                                                  work_dir):
            print("    closing scene: editorial product card")
        elif visual and scene_video_clip(visual, product_hint, on_text, n == 1,
                                         duration, clip_path, work_dir,
                                         queries=sq.get(n) or sq.get(i + 1),
                                         room=sq.get(0)):
            pass
        else:
            # No text-only cards, in any scene (Ian, 2026-12-22, on a reel that opened on
            # one). The old rule let a reel out with up to half its scenes as cards.
            for f in work_dir.iterdir():
                f.unlink()
            work_dir.rmdir()
            raise ReelHeld(f"scene {n}/{len(scenes)} found no real footage")
        scene_clips.append(clip_path)

        if vo:
            voiceover_full.append(vo)

    audio_path = work_dir / "voiceover.mp3"
    vo_text = " ... ".join(voiceover_full) if voiceover_full else script.get("hook", "")
    try:
        asyncio.run(render_voiceover(vo_text, audio_path))
    except Exception as e:
        # No silent reels (2026-11-06): the old fallback shipped music-only videos during
        # the edge-tts outage, and two were published (reel-2026-10-12-002, -10-13-003).
        # Hold the reel instead; it renders on the next run once the voice works.
        for f in work_dir.iterdir():
            f.unlink()
        work_dir.rmdir()
        raise ReelHeld(f"voiceover failed ({str(e)[:120]})")

    out_path = REEL_DIR / f"{stem}.mp4"
    music_path = pick_music_bed(script)
    if music_path:
        print(f"    music bed: {music_path.name}")
    ffmpeg_concat_with_audio(scene_clips, audio_path, out_path,
                             music_path=music_path)

    # Cleanup
    for f in work_dir.iterdir():
        f.unlink()
    work_dir.rmdir()

    # Belt and braces: a voiced reel measures about -20 dB mean, music-only about -37 dB.
    vol = mean_volume_db(out_path)
    if vol is not None and vol < -30:
        out_path.rename(out_path.with_suffix(".silent.mp4"))
        raise ReelHeld(f"audio too quiet ({vol:.1f} dB mean) - voiceover missing")
    size_kb = out_path.stat().st_size // 1024
    print(f"  ✓ {out_path.name} ({size_kb} KB, {vol if vol is not None else '?'} dB mean)")
    return out_path


def mean_volume_db(path: Path):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-af", "volumedetect",
                        "-vn", "-f", "null", "-"], capture_output=True, text=True)
    m = re.search(r"mean_volume:\s*(-?[\d.]+) dB", r.stderr)
    return float(m.group(1)) if m else None


def update_queue(script_path: Path, video_path: Path):
    if not QUEUE_PATH.exists():
        return
    queue = json.loads(QUEUE_PATH.read_text())
    rel_script = str(script_path.relative_to(ROOT))
    rel_video = str(video_path.relative_to(ROOT))
    video_url = f"{RAW_URL_BASE}/{rel_video}"

    changed = False
    for entry in queue:
        if entry.get("script_path") == rel_script and entry.get("status") == "awaiting_video":
            entry["status"] = "ready"
            entry["video_url"] = video_url
            entry["image_url"] = video_url
            changed = True
            break
    if changed:
        QUEUE_PATH.write_text(json.dumps(queue, indent=2))


def main():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    # Render any script from the last week that still has no video, not just today's.
    # The content engine stamps scripts ~17:00 UTC and this job has run on schedules
    # that land on the following calendar day, so an exact-date glob printed "No
    # scripts for <today>" and exited green while yesterday's three scripts sat
    # permanently unrendered. Same bug the daily poster had one stage downstream.
    LOOKBACK_DAYS = 7
    base = datetime.now(timezone.utc)
    candidates = []
    for back in range(LOOKBACK_DAYS + 1):
        day = (base - timedelta(days=back)).strftime("%Y-%m-%d")
        candidates += sorted(SCRIPT_DIR.glob(f"reel-{day}-*.json"))
    candidates = [c for c in candidates if not (REEL_DIR / f"{c.stem}.mp4").exists()
                  and not (REEL_DIR / f"{c.stem}.held").exists()]
    # The lookback window reaches back past the 2026-08-26 honesty rules, so the
    # backlog still holds scripts with invented experience. One rendered here with
    # "SO I GAVE UP" burned into the frame. On-screen text was never gated - only
    # captions were - so nothing downstream would have caught it before posting.
    keep = []
    for c in candidates:
        try:
            data = json.loads(c.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        blob = " ".join([
            str(data.get("hook", "")), str(data.get("caption", "")),
            " ".join(str(sc.get("on_screen_text", "")) for sc in data.get("scenes", []) or []),
            " ".join(str(sc.get("voiceover", "")) for sc in data.get("scenes", []) or []),
        ])
        bad = fabrication_match(blob)
        if bad:
            print(f"  SKIP {c.name} — fabricated experience in script: {bad!r}")
            continue
        keep.append(c)
    candidates = keep
    # Newest first, capped. The first run with a widened window found a multi-day
    # backlog, rendered 20-odd reels and hit the 30-minute job timeout mid-render.
    # We post one reel a day, so a handful of fresh ones per run keeps the poster
    # stocked without ever approaching the cap - and newest-first means the reel that
    # ships is the one built from the most recent trending data.
    # 2 (was 4): each reel now screens real video per scene, and we post one a day.
    MAX_PER_RUN = 2
    candidates = sorted(candidates, reverse=True)[:MAX_PER_RUN]
    if not candidates:
        print(f"[reel-producer] No unrendered scripts in the last "
              f"{LOOKBACK_DAYS} days (as of {today}). Done.")
        return

    print(f"[reel-producer] {len(candidates)} scripts to render")
    failures = 0
    attempted = 0
    for script_path in candidates:
        video_path = REEL_DIR / f"{script_path.stem}.mp4"
        if video_path.exists():
            print(f"  {video_path.name} already exists, skipping")
            continue
        attempted += 1
        try:
            out = produce_reel(script_path)
            if out:
                update_queue(script_path, out)
            else:
                failures += 1
                print(f"  produce_reel returned None for {script_path.name}")
        except ReelHeld as e:
            (REEL_DIR / f"{script_path.stem}.held").write_text(str(e))
            print(f"  HELD {script_path.name} — {e}")
            attempted -= 1   # held, not rendered and not failed
        except Exception as e:
            failures += 1
            print(f"  ERROR producing {script_path.name}: {e}")

    # Per AGENT COORDINATION PROTOCOL — log before the possible sys.exit
    rendered = attempted - failures
    append_log_entry(
        agent="Reel Producer",
        ran=f"Rendered {rendered}/{attempted} MP4s for {today}" + (f" ({failures} failed)" if failures else ""),
        changed=f"social/reels/reel-{today}-*.mp4, social/post_queue.json" if rendered else "none",
        external="none",
        hint=f"IG Poster has {rendered} new Reels ready for 14:00 + 22:00 UTC slots" if rendered else "No new Reels today — IG Poster should use backlog",
    )

    if failures:
        print(f"[reel-producer] FAIL: {failures}/{attempted} reels failed to render")
        sys.exit(1)
    print(f"[reel-producer] OK: {attempted} reels rendered")


if __name__ == "__main__":
    main()

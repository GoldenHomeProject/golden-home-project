"""GHP Content Engine — Agent 2 of the flywheel.

Generates 3 Reel scripts per day from a hand-crafted copy library
(social/copy_library.json). Replaces the prior LLM-driven generator —
the Claude Code CLI was unreliable for batch JSON gen and burned
subscription minutes silently. The template approach is deterministic,
free, and ships predictable Madison-Ave-quality copy.

Outputs per script:
- automation/scripts/reel-<date>-NNN.json — full production spec
- Appended to social/post_queue.json — ready for instagram-poster.yml

Selection rules:
- Only DM keywords with status='live' in dm_keyword_registry.json are eligible
  (otherwise the comment-to-DM funnel silently fails and we earn $0)
- Variants are picked to (a) maximize hook-category diversity over the last
  7 days of shipped scripts and (b) avoid back-to-back use of the same variant

The reel-producer agent consumes these script JSONs to render actual MP4s.
"""
import hashlib
import json
import random
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# Dead opener patterns — STRATEGY_2026-04-30.md confirmed 15+ consecutive posts
# at 0 likes/comments using these. Hard-block at script-generation time so
# no future regression can ship them. Match is case-insensitive on .lower().
DEAD_HOOK_PATTERNS = [
    re.compile(r"^\s*\$\d"),                    # "$47 fixed my couch..."
    re.compile(r"^\s*i\s+spent\s+\$?\d"),       # "I spent $89 on a pillow..."
    re.compile(r"^\s*i\s+spent\s+(only\s+)?\$"),# "I spent only $X..."
]


def _is_dead_hook(hook: str) -> bool:
    h = hook.lower()
    return any(p.match(h) for p in DEAD_HOOK_PATTERNS)


def stat_led(hook: str, scene1: dict | None = None) -> bool:
    """A hook (or first on-screen card) that opens on a number.

    "106,545 reviews on one twin mattress protector" opened reel after reel through
    September 2026 and every one earned 0 likes. Nobody stops scrolling for a count;
    they stop for their own cabinet. The count can appear later as proof, once.
    """
    first = (scene1 or {})
    return bool(re.search(r"\d", hook[:60])
                or re.search(r"\d", str(first.get("on_screen_text", "")))
                or re.search(r"\d", str(first.get("voiceover", ""))[:60]))


# One product should not front two reels in a week, whatever the hook. The 7-day
# variant check alone let the mattress protector post on 9/23, 9/24 and 9/26.
KEYWORD_COOLDOWN_DAYS = 7


def recently_used_keywords(days: int = KEYWORD_COOLDOWN_DAYS) -> set:
    """Keywords, ASINs and product names featured recently.

    By product, not just keyword: the same Etekcity scale is live under ETEKCITY,
    DIGITAL, BODY and WEIGHT, and two "Queen Size 4 Piece Sheet Set" listings sit
    under SIZE and SHEET. A keyword-only cooldown would post the scale four days
    running."""
    used = set()
    cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
    for f in SCRIPT_DIR.glob("reel-*.json"):
        if f.stat().st_mtime < cutoff:
            continue
        try:
            data = json.loads(f.read_text())
        except Exception:
            continue
        aff = data.get("affiliate_strategy") or {}
        for k in ("dm_keyword", "amazon_asin", "primary_product"):
            if aff.get(k):
                used.add(str(aff[k]).strip().lower())
        # The opener too: three different sheet sets were rewritten with the same
        # "fitted sheet pops off the same corner" hook.
        if data.get("hook"):
            used.add("hook:" + data["hook"].strip().lower())
    return used


def in_policy(entry: dict) -> bool:
    """>= $5 and >= 4.5 stars. The $35 cap is gone (Ian, 2026-11-30: "find the best
    selling items at any price") -- it is what kept reels on sheets and shower liners
    while Owala bottles and Echo Spots topped the whole-store chart."""
    p = re.search(r"[\d,]+\.\d{2}", str(entry.get("verified_price") or ""))
    s = re.search(r"\d+(?:\.\d+)?", str(entry.get("verified_stars") or ""))
    if p and float(p.group().replace(",", "")) < 5:
        return False
    return not (s and float(s.group()) < 4.5)


def _cooling(entry: dict, used: set) -> bool:
    return any(str(entry.get(k, "")).strip().lower() in used
               for k in ("keyword", "asin", "product_name") if entry.get(k))

sys.path.insert(0, str(Path(__file__).parent))
from agent_log import append_log_entry
from content_quality_gate import drop_review_sentences, fabrication_match, generic_opener, uses_reviews

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_DIR = ROOT / "automation" / "scripts"
SCRIPT_DIR.mkdir(parents=True, exist_ok=True)
SOCIAL_DIR = ROOT / "social"
TREND_FEED = SOCIAL_DIR / "trend_feed.json"
QUEUE_PATH = SOCIAL_DIR / "post_queue.json"
DM_REGISTRY_PATH = SOCIAL_DIR / "dm_keyword_registry.json"
COPY_LIBRARY_PATH = SOCIAL_DIR / "copy_library.json"

AMAZON_TAG = "goldenhomep0a-20"
DAILY_SCRIPT_COUNT = 3


def load_live_dm_entries() -> list[dict]:
    """Return registry entries with status='live' — the ONLY products the
    content engine is allowed to ship, because only these have a working
    comment-to-DM Meta automation behind them."""
    if not DM_REGISTRY_PATH.exists():
        return []
    reg = json.loads(DM_REGISTRY_PATH.read_text())
    return [e for e in reg.get("entries", []) if e.get("status") == "live"]


def affiliate_url_for(asin: str) -> str:
    return f"https://www.amazon.com/dp/{asin}?tag={AMAZON_TAG}"


# Voice and structure rules formerly enforced via LLM system prompt now live in
# docs/BRAND_VOICE.md and are baked into copy_library.json hand-crafted variants.

# Hook category rotation — Content Engine picks categories that have been
# used the LEAST over the last 7 days of scripts, to force voice variety.
HOOK_CATEGORIES = [
    "confession",
    "confrontation",
    "sensory",
    "before_after",
    "question",
    "story_fragment",
    "micro_insight",
    "wrong_until_right",
]


def recent_hook_categories(days: int = 7) -> dict[str, int]:
    """Count hook categories used in the last N days of script files."""
    from collections import Counter
    counts = Counter({c: 0 for c in HOOK_CATEGORIES})
    if not SCRIPT_DIR.exists():
        return dict(counts)
    cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
    for f in SCRIPT_DIR.glob("reel-*.json"):
        if f.stat().st_mtime < cutoff:
            continue
        try:
            data = json.loads(f.read_text())
            cat = data.get("hook_category")
            if cat in counts:
                counts[cat] += 1
        except Exception:
            continue
    return dict(counts)


def pick_under_used_categories(n: int) -> list[str]:
    """Return N hook categories, biased toward the least-used in the last 7 days."""
    counts = recent_hook_categories()
    ranked = sorted(HOOK_CATEGORIES, key=lambda c: counts.get(c, 0))
    return ranked[:n]


def load_trends() -> list[dict]:
    if not TREND_FEED.exists():
        print("[content-engine] No trend_feed.json — cannot generate without trends.")
        return []
    feed = json.loads(TREND_FEED.read_text())
    return feed.get("opportunities", [])


def load_copy_library() -> dict:
    if not COPY_LIBRARY_PATH.exists():
        raise RuntimeError(
            f"copy_library.json not found at {COPY_LIBRARY_PATH}. "
            "The content engine needs hand-crafted variants per live DM keyword."
        )
    return json.loads(COPY_LIBRARY_PATH.read_text())


def recently_used_variant_ids(days: int = 7) -> set:
    """Hash each shipped variant by (dm_keyword + hook + first scene voiceover)
    so we can avoid shipping the same variant twice in a 7-day window.

    Scans BOTH automation/scripts/ (shipped) and automation/content-review-queue/
    (quality-gate rejected). Counting rejects as "used" prevents the doom loop
    where a bad variant gets re-picked every day because rejection moves the
    script out of SCRIPT_DIR (incident 2026-05-21: LINK[3] + PILLOW[0])."""
    used = set()
    cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
    review_queue = ROOT / "automation" / "content-review-queue"
    for d in (SCRIPT_DIR, review_queue):
        if not d.exists():
            continue
        for f in d.glob("reel-*.json"):
            if f.stat().st_mtime < cutoff:
                continue
            try:
                data = json.loads(f.read_text())
                kw = (data.get("affiliate_strategy") or {}).get("dm_keyword", "")
                hook = data.get("hook", "")
                used.add(_variant_id(kw, hook))
            except Exception:
                continue
    return used


def _variant_id(keyword: str, hook: str) -> str:
    return hashlib.md5(f"{keyword}|{hook}".encode()).hexdigest()[:12]


def _disclosure_for(registry_entry: dict) -> str:
    """Return the FTC affiliate disclosure line matching this keyword's
    actual destination. Keywords rerouted to Impact direct merchants must
    NOT claim to be Amazon affiliate links — that's both inaccurate and
    weakens FTC compliance.

    BUG-FIX 2026-05-14: the registry uses subnet-qualified network names
    ("impact_direct", "impact_maas_to_amazon"); the prior exact-match
    against "impact" silently fell through to the Amazon default, so
    every Impact-rerouted reel for 3+ weeks claimed "Amazon affiliate"
    when the link actually pays via Impact. Now matches by prefix.
    """
    network = (registry_entry or {}).get("affiliate_network", "amazon").lower()
    if network.startswith("impact") or network.startswith("cj") or network.startswith("shareasale") or network.startswith("awin"):
        return "Affiliate link — I earn a small commission at no extra cost to you."
    # default: Amazon Associates
    return "Amazon affiliate — I earn a small commission at no extra cost to you."


# ", rated 4.6 stars across 1,200 reviews" / " and it holds 4.7 stars" at the end of a sentence.
_RATING_TAIL = re.compile(
    r"(?:,\s*(?:and\s+)?|\s+and\s+|\s+)(?:it\s+|it's\s+|is\s+)*"
    r"(?:rated|sitting\s+(?:at|near)|sits\s+at|holds|holding|with|at)\s+(?:a\s+|an\s+|about\s+|nearly\s+|near\s+)*"
    r"[1-5](?:\.\d)?[- ]stars?\b[^.!?;]*(?=[.!?]|$)", re.I)


def without_reviews(variant: dict) -> Optional[dict]:
    """The variant with every use of Amazon ratings or reviews taken out, or None if that breaks it.

    Associates Program Policies 2(t): not in captions, voiceover or on-screen text. 203 of the
    214 variants in copy_library.json quoted a rating on 2026-12-29, so clean rather than
    reject: trim a trailing "rated 4.6 stars across N reviews", then drop whole sentences.
    """
    def clean(text) -> str:
        text = str(text or "")
        if not uses_reviews(text):
            return text
        out = []
        for sentence in re.split(r"(?<=[.!?])\s+", text):
            trimmed = _RATING_TAIL.sub("", sentence)
            # "It's rated 4.7 stars." trims to a stub: the sentence was only the rating.
            out.append(trimmed if len(trimmed.split()) >= 5 else drop_review_sentences(sentence))
        return drop_review_sentences(" ".join(p for p in out if p))

    v = json.loads(json.dumps(variant))
    for k in ("hook", "beat1", "turn", "result", "caption"):
        if v.get(k):
            v[k] = clean(v[k])
            if not v[k]:
                return None
    scenes = v.get("scenes") or []
    kept = []
    for i, sc in enumerate(scenes):
        new = {**sc, "on_screen_text": clean(sc.get("on_screen_text")), "voiceover": clean(sc.get("voiceover"))}
        if any(sc.get(k) and not new[k] for k in ("on_screen_text", "voiceover")):
            # A middle beat of a plain reel can go. The opener, the closing call to action and
            # the labelled formats (countdown, versus, mistake) need every scene.
            if i in (0, len(scenes) - 1) or v.get("reel_format") not in (None, "", "problem_fix"):
                return None
            continue
        kept.append(new)
    if scenes and len(kept) < 3:
        return None
    v["scenes"] = kept
    return v


def _build_caption(variant: dict, keyword: str, hashtags: list[str], registry_entry: Optional[dict] = None) -> str:
    """Assemble the IG caption from variant components. Follows the AIDA
    structure mandated by docs/BRAND_VOICE.md: HOOK -> BEAT 1 -> TURN ->
    RESULT -> DM CTA -> hashtags."""
    parts = [
        variant["hook"],
        "",
        variant["beat1"],
        "",
        variant["turn"],
        "",
        variant["result"],
        "",
        f"Comment {keyword} and I'll reply with the link.",
        _disclosure_for(registry_entry or {}),
        "",
        " ".join(hashtags),
    ]
    return "\n".join(parts).strip()


def _pick_hashtags(library: dict, registry_entry: dict, max_tags: int = 4) -> list[str]:
    pools = library.get("hashtag_pools", {})
    seen = []
    for cat in registry_entry.get("categories", []):
        for tag in pools.get(cat, []):
            if tag not in seen:
                seen.append(tag)
            if len(seen) >= max_tags:
                return seen
    # Top up with default pool
    for tag in pools.get("_default", []):
        if tag not in seen:
            seen.append(tag)
        if len(seen) >= max_tags:
            break
    return seen[:max_tags] if seen else ["#amazonhomefinds"]



def chart_now_asins(max_age_days: int = 3) -> set:
    """ASINs on today's all-category best-seller scan (chart_scan.py), if it is fresh."""
    try:
        d = json.loads((Path(__file__).resolve().parent.parent / "social" / "chart_now.json").read_text())
        from datetime import datetime as _dt, timezone as _tz
        if (_dt.now(_tz.utc) - _dt.fromisoformat(d["captured_at"])).days > max_age_days:
            return set()
        return {i["asin"] for i in d.get("items", [])}
    except (OSError, ValueError, KeyError):
        return set()


_TEXTILE = re.compile(r"sheet|pillow|blanket|throw|comforter|duvet|bedding|mattress|"
                      r"shower curtain|liner|towel|washcloth|blackout|curtain", re.I)


def _textile(entry: dict) -> bool:
    return bool(_TEXTILE.search(str(entry.get("product_name", ""))))


def chart_order(max_age_days: int = 3) -> dict:
    """asin -> sort key. Whole-store charts (Top / New / Movers) before sub-charts.

    Rank 3 on the Bath sub-chart is a shower liner; rank 3 in all of Home is an Owala
    bottle. Treating both as "on the chart" is why reels kept showing textiles.
    """
    try:
        d = json.loads((Path(__file__).resolve().parent.parent / "social" / "chart_now.json").read_text())
        from datetime import datetime as _dt, timezone as _tz
        if (_dt.now(_tz.utc) - _dt.fromisoformat(d["captured_at"])).days > max_age_days:
            return {}
        out = {}
        for i in d.get("items", []):
            k = (i.get("source") not in ("top", "movers"), i.get("rank") or 99)
            if i.get("asin") and (i["asin"] not in out or k < out[i["asin"]]):
                out[i["asin"]] = k
        return out
    except (OSError, ValueError, KeyError):
        return {}

def generate_scripts(opportunities: list[dict], n: int = DAILY_SCRIPT_COUNT) -> list[dict]:
    """Pick N variants from copy_library.json, balanced across hook categories
    and avoiding 7-day repetition. opportunities is accepted for backward compat
    with the workflow but is now informational only — variants live in the
    library, not the trend feed."""
    library = load_copy_library()
    variants_by_kw = library.get("variants", {})

    live_dm = load_live_dm_entries()
    if not live_dm:
        print("[content-engine] dm_keyword_registry has no live entries — refusing to ship.")
        return []

    by_kw = {e["keyword"]: e for e in live_dm}
    used = recently_used_variant_ids(days=7)
    cooling = recently_used_keywords()

    # Build the candidate pool: (keyword, variant) tuples for every live keyword
    # that has at least one library variant.
    pool = []
    blocked_dead = blocked_stat = 0
    for kw, entries in variants_by_kw.items():
        if kw not in by_kw or not in_policy(by_kw[kw]) or _cooling(by_kw[kw], cooling):
            continue
        for variant in entries:
            if _is_dead_hook(variant.get("hook", "")):
                blocked_dead += 1
                continue
            if stat_led(variant.get("hook", ""), (variant.get("scenes") or [{}])[0]):
                blocked_stat += 1
                continue
            if "hook:" + variant.get("hook", "").strip().lower() in cooling:
                continue
            vid = _variant_id(kw, variant["hook"])
            if vid in used:
                continue
            pool.append((kw, variant))
    if blocked_dead:
        print(f"[content-engine] Hard-blocked {blocked_dead} variant(s) matching dead hook patterns ($X / 'I spent $X').")
    if blocked_stat:
        print(f"[content-engine] Skipped {blocked_stat} variant(s) that open on a number.")

    if not pool:
        print("[content-engine] No fresh variants available — falling back to oldest used variants.")
        for kw, entries in variants_by_kw.items():
            if kw not in by_kw or not in_policy(by_kw[kw]):  # fallback ignores the product cooldown: a repeat beats no post
                continue
            for variant in entries:
                if _is_dead_hook(variant.get("hook", "")):
                    continue  # never resurface dead patterns even in fallback
                if stat_led(variant.get("hook", ""), (variant.get("scenes") or [{}])[0]):
                    continue
                pool.append((kw, variant))

    if not pool:
        print("[content-engine] copy_library.json has no variants for any live DM keyword. Cannot ship.")
        return []

    # Diversify: prefer variants whose hook category is least-used in the last 7 days,
    # and rotate across distinct DM keywords so we don't ship 3 PILLOW reels in one day.
    # Last line of defence for Instagram / YouTube. The gate used to run only in
    # promote_vetted, so a fabricated variant sitting in copy_library.json shipped
    # straight to the reel caption — that is how the "4am, your neck won't turn left"
    # and "I avoided opening this cabinet for two whole years" posts went out. Drop
    # any variant claiming experience nobody here had, before it can be picked.
    clean_pool = []
    for kw, original in pool:
        variant = without_reviews(original)
        if variant is None:
            print(f"[content-engine] rejected {kw} variant — nothing left without its Amazon ratings")
            continue
        # Include the SCENES, not just the prose fields. This gate checked
        # hook/beat1/turn/result/caption only, while reel_producer gates the whole
        # rendered script — so a variant with a clean hook and an on-screen card
        # reading "THIS WAS EVERY DAY" passed here, got written to a script file, and
        # was then silently dropped at render time. 23 of 75 scripts (31%) since
        # 2026-08-20 died that way, and one of them (reel-2026-09-08-003) still had a
        # queue entry pointing at a video that was never produced, so the post would
        # have 404'd. The two gates have to agree on what they are reading.
        parts = [str(variant.get(k, "")) for k in
                 ("hook", "beat1", "turn", "result", "caption")]
        for sc in variant.get("scenes") or []:
            parts += [str(sc.get("on_screen_text", "")), str(sc.get("voiceover", ""))]
        blob = " ".join(parts)
        bad = fabrication_match(blob)
        if bad:
            print(f"[content-engine] rejected {kw} variant — fabricated experience: {bad!r}")
            continue
        stock = generic_opener(str(variant.get("hook", "")))
        if stock:
            print(f"[content-engine] rejected {kw} variant — stock AI opener: {stock!r}")
            continue
        clean_pool.append((kw, variant))
    if not clean_pool:
        print("[content-engine] every variant claims first-hand experience or leans on Amazon ratings. "
              "Refusing to ship. Run automation/clean_copy_library.py.")
        return []
    pool = clean_pool

    hook_counts = recent_hook_categories(days=7)
    random.shuffle(pool)  # tiebreak randomness
    # Products on today's best-seller chart first (Ian, 2026-11-04: 4 of the last 8 reels
    # featured products no longer charting), then the least-used hook category.
    on_chart = chart_now_asins()
    if on_chart:   # Ian, 2026-11-04: only trending products, no non-chart fallback
        pool = [kv for kv in pool if by_kw[kv[0]].get("asin") in on_chart]
        if not pool:
            print("[content-engine] no variants for today's chart products - writing none")
            return []
    # Whole-store chart rank first (2026-12-01), then the least-used hook category.
    order = chart_order()
    pool.sort(key=lambda kv: (by_kw[kv[0]].get("asin") not in on_chart,
                              order.get(by_kw[kv[0]].get("asin"), (True, 99)),
                              hook_counts.get(kv[1].get("hook_category", ""), 0)))
    print(f"[content-engine] {sum(1 for kw, _ in pool if by_kw[kw].get('asin') in on_chart)} "
          f"of {len(pool)} candidate variants are on today's chart")

    picked = []
    used_kws = []
    for kw, variant in pool:
        if len(picked) >= n:
            break
        # Avoid back-to-back same keyword in this batch (allow if pool exhausted)
        if used_kws.count(kw) >= max(1, n // max(1, len(by_kw))):
            continue
        # …and never the same product twice in one batch under a different keyword.
        if any(by_kw[p][k] and by_kw[p][k] == by_kw[kw].get(k)
               for p, _ in picked for k in ("asin", "product_name") if k in by_kw[p]):
            continue
        if any(v["hook"].strip().lower() == variant["hook"].strip().lower() for _, v in picked):
            continue
        # At most one bedding/bath textile per day (Ian, 2026-11-30: "not bedding/staples").
        if _textile(by_kw[kw]) and any(_textile(by_kw[p]) for p, _ in picked):
            continue
        picked.append((kw, variant))
        used_kws.append(kw)

    # If we still need more (e.g. only one live keyword), drop the diversity rule
    if len(picked) < n:
        for kw, variant in pool:
            if len(picked) >= n:
                break
            if any(p[0] == kw and p[1]["hook"] == variant["hook"] for p in picked):
                continue
            picked.append((kw, variant))

    scripts = []
    for kw, variant in picked:
        entry = by_kw[kw]
        hashtags = _pick_hashtags(library, entry)
        caption = _build_caption(variant, kw, hashtags, registry_entry=entry)
        scenes = json.loads(json.dumps(variant["scenes"]).replace("{KEYWORD}", kw))
        scripts.append({
            "hook_category": variant["hook_category"],
            "hook": variant["hook"],
            "reel_format": variant.get("reel_format") or "problem_fix",
            "scenes": scenes,
            "caption": caption,
            "hashtags": hashtags,
            "specific_falsifiable_detail": variant.get("turn", "")[:200],
            "affiliate_strategy": {
                "primary_product": entry["product_name"],
                "dm_keyword": entry["keyword"],
                "amazon_asin": entry["asin"],
                "amazon_affiliate_url": affiliate_url_for(entry["asin"]),
                "asin_pending": False,
                "fallback_brands": [],
                # BUG-FIX 2026-05-14: stamp the registry's true affiliate
                # network onto every script. Downstream (DM automation,
                # attribution stamp, future per-channel routing) needs to
                # know whether this is Amazon (3-4%) or Impact (~20%); the
                # caption disclosure now also keys off this. Defaults to
                # "amazon" for back-compat with entries that pre-date the
                # 2026-05-03 reroutes.
                "affiliate_network": entry.get("affiliate_network", "amazon"),
                "affiliate_url": entry.get("affiliate_url"),
            },
        })
    return scripts


# Compatibility stub — keeps the legacy structured arg shape from the prior
# LLM-driven path. Anything that called generate_scripts() with opportunities
# still works; the args are now informational.


def persist_script(script: dict, date_str: str, seq: int) -> Path:
    """Write the full production spec as JSON for the reel-producer."""
    path = SCRIPT_DIR / f"reel-{date_str}-{seq:03d}.json"
    payload = {
        "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "date": date_str,
        "seq": seq,
        **script,
    }
    path.write_text(json.dumps(payload, indent=2))
    return path


def enqueue_for_posting(script: dict, script_path: Path, date_str: str, seq: int):
    """Append a queue entry that the reel-producer will later fill with video_url."""
    queue = []
    if QUEUE_PATH.exists():
        queue = json.loads(QUEUE_PATH.read_text())

    affiliate = script.get("affiliate_strategy", {}) or {}
    # ASIN must be filled in by the pre-ship Chrome lookup step (fill_asins.py)
    # before the producer renders a video. Until then the queue entry is gated
    # at "awaiting_asin" so the reel-producer + poster skip it.
    asin_ready = bool(affiliate.get("amazon_asin"))
    initial_status = "awaiting_video" if asin_ready else "awaiting_asin"

    entry = {
        "name": f"reel_{date_str}_{seq:03d}",
        "status": initial_status,
        "script_path": str(script_path.relative_to(ROOT)),
        "media_type": "REELS",
        "video_url": None,  # filled by reel-producer after MP4 is committed
        "caption": script.get("caption", ""),
        "hashtags": script.get("hashtags", []),
        "affiliate": affiliate,
        "hook": script.get("hook", ""),
    }
    queue.append(entry)
    QUEUE_PATH.write_text(json.dumps(queue, indent=2))


def main():
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    print(f"[content-engine] Starting {date_str}")

    opps = load_trends()
    if not opps:
        print("[content-engine] No trends available. Exiting cleanly.")
        return

    print(f"[content-engine] {len(opps)} opportunities available, generating top {DAILY_SCRIPT_COUNT}")
    try:
        scripts = generate_scripts(opps, DAILY_SCRIPT_COUNT)
    except Exception as e:
        print(f"[content-engine] Claude generation failed: {e}")
        return

    written = []
    for i, script in enumerate(scripts, start=1):
        path = persist_script(script, date_str, i)
        enqueue_for_posting(script, path, date_str, i)
        written.append((path.name, script))
        print(f"  Wrote {path.name} — hook: {script.get('hook', '')[:80]}")

    print(f"[content-engine] {len(scripts)} scripts queued, awaiting video production.")

    # Per AGENT COORDINATION PROTOCOL — append to the shared log
    hook_summary = " | ".join(
        f"{w[1].get('hook_category', '?')}: {w[1].get('hook', '')[:50]}"
        for w in written
    ) or "no scripts generated"
    append_log_entry(
        agent="Content Engine",
        ran=f"Generated {len(written)} Reel scripts from {len(opps)} trend opportunities",
        changed=f"automation/scripts/reel-{date_str}-*.json, social/post_queue.json",
        external="none",
        hint=f"Quality Gate should review before Reel Producer renders. Hooks: {hook_summary}",
    )


if __name__ == "__main__":
    main()

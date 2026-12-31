"""GHP Content Quality Gate — rejects scripts that violate docs/BRAND_VOICE.md.

Runs between Content Engine and Reel Producer. Scripts that pass are left
in place. Scripts that fail are moved to `automation/content-review-queue/`
and removed from social/post_queue.json so Reel Producer never sees them.

Exit code: 0 always (this is a filter, not an error). Summary printed to stdout.

Reasons a script gets rejected (from docs/BRAND_VOICE.md):
1. Opens with a banned phrase
2. >5 hashtags
3. Product named before line 3
4. Contains banned hashtags
5. >1 exclamation mark
6. >1 long ALL CAPS word (>4 letters)
7. Missing falsifiable detail (no number/dimension in caption)
8. Contains banned hype words (amazing, game-changer, insane, etc.)
"""
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_DIR = ROOT / "automation" / "scripts"
REVIEW_QUEUE = ROOT / "automation" / "content-review-queue"
REVIEW_QUEUE.mkdir(parents=True, exist_ok=True)
POST_QUEUE = ROOT / "social" / "post_queue.json"

BANNED_OPENERS = [
    r"^\s*i\s+spent\s+\$",
    r"^\s*\$\d+\s+turned\s+my",
    r"^\s*\$\d+\s+made\s+my",
    r"^\s*\$\d+\s+fixed\s+my",
    r"^\s*i\s+tested",
    r"^\s*you\s+need\s+this",
    r"^\s*game\s+changer",
    r"^\s*stop\s+scrolling",
    r"^\s*pov:",
    r"^\s*\$\d",  # any price-leading
    # Added 2026-08-28. These are the openers every AI-written affiliate caption uses;
    # Ian flagged the posts as reading machine-written and these were why. They are not
    # dishonest, so the fabrication rule never caught them — they are just generic.
    r"^\s*picture\s+this",
    r"^\s*imagine\s+(this|if)",
    r"^\s*let'?s\s+be\s+(honest|real)",
    r"^\s*here'?s\s+the\s+thing",
    r"^\s*we'?ve\s+all\s+been\s+there",
    r"^\s*ever\s+(wonder|notice|feel)",
    r"^\s*tired\s+of\s+",
    r"^\s*say\s+goodbye\s+to",
    r"^\s*in\s+today'?s\s+world",
    r"^\s*if\s+you'?re\s+like\s+most",
]

BANNED_HASHTAGS = {
    "#gamechanger", "#musthave", "#viral", "#trending", "#fyp",
}

BANNED_HYPE_WORDS = [
    r"\bamazing\b", r"\bgame[-\s]?changer\b", r"\byou\s+won'?t\s+believe\b",
    r"\binsane\b", r"\bliterally\b", r"\blife[-\s]?changing\b",
    r"\bmust[-\s]?have\b", r"\bviral\b", r"\bobsessed\b",
]

FALSIFIABLE_PATTERN = re.compile(
    r"(\b\d+\s*(in|inch|inches|lb|lbs|oz|ml|ft|feet|cm|mm|year|yr|month|day|hour|minute|star|review|degree|deg|tier)s?\b"
    r"|\b\d+[,.]?\d*\s*(reviews?|ratings?|stars?)\b"
    r"|\b\d+%"                  # BUG-FIX 2026-05-13: dropped trailing \b — '%' is non-word so '\b' before whitespace never fires; killed every percent-bearing caption for 3+ weeks
    r"|\$\d+(?!\s+(turned|made|fixed|spent))"  # $-amount as falsifiable detail, NOT as banned opener
    r"|\b\d+\s*piece\b)",
    re.IGNORECASE,
)

# Session 7: comment-to-DM CTA is mandatory (see docs/BRAND_VOICE.md + docs/REVENUE_RESEARCH_2026-04-21.md)
DM_CTA_PATTERN = re.compile(
    r"\bcomment\s+[A-Z]{3,}\b.*\b(dm|message|send|reply)\b",
    re.IGNORECASE,
)

# ASIN -> canonical brand substring(s) the primary_product MUST contain.
# Independent second source of truth so that an inconsistent edit to
# dm_keyword_registry.json (ASIN swapped without matching product_name swap)
# is caught BEFORE the reel goes live. Born of the 2026-04-25 dead-ASIN
# incident (0/902 conversion when 82% of agent-generated ASINs were
# hallucinated). Match is case-insensitive; "any of these substrings present"
# in primary_product. Keep this list short and only add an ASIN once its
# Amazon listing has been manually verified — adding an unverified ASIN here
# defeats the point of the second source of truth.
ASIN_CANONICAL_PRODUCT = {
    "B01M0TS64K": ["simple houseware", "sliding basket"],
    "B07YL7VD32": ["eli & elm", "eli and elm"],
    "B0B4SPP3ZN": ["mamma mia"],
    "B08PP48979": ["cosori"],
    "B09CSS6YL4": ["motion sensor night light", "led motion sensor"],
    "B07ZL2BFMP": ["scrub daddy"],
    "B099S9DXT7": ["govee"],
    "B099NTSWD9": ["foodsaver"],
    "B00DU5SRIY": ["pink stuff", "stardrops"],
    "B00BAGTNAQ": ["chomchom", "chom chom"],
}


# Shared with content_engine.py so the Instagram / YouTube path enforces the same rule
# instead of trusting copy_library.json to already be clean.
FABRICATED_EXPERIENCE = re.compile(
        r"\b(i\s+(added|bought|found|tried|own|owned|tested|used|use|swapped|installed|"
        r"keep|kept|had|have|avoided|spent|stopped|started|lost|struggled|dealt|lived|"
        r"replaced|switched|ordered|grabbed|noticed|realized|realised)\b|"
        r"my\s+(kitchen|cabinet|closet|pantry|bathroom|bedroom|desk|nightstand|home|"
        r"drawer|counter|apartment|house|dorm|shelf|sink|floor|room|neck|back|sleep)\b|"
        r"(three|two|four|five|six|ten)\s+(weeks|months|years)\s+ago|"
        r"for\s+(two|three|four|five|ten)\s+(whole\s+)?years|"
        r"last\s+(month|week|year)\s+i\b|i'?ve\s+been|i'?d\s+been|"
    # Added 2026-09-09. On-screen card "THIS WAS EVERY DAY" shipped in a live reel:
    # a past-tense claim about lived routine with no "I" or "my" in it, so every
    # earlier pattern missed it. Narrated before/after framing implies experience
    # just as strongly as first person does.
    r"this\s+was\s+(every|my|the)\b|that\s+was\s+(every|my)\b|"
    r"\bused\s+to\s+(be|have|take|do)\b|"
    r"\bfor\s+(months|years)\s+(this|it|i)\b|"
    # Regret/hindsight framing is the same fabricated claim in a softer voice. A pin
    # description shipped "the bathroom storage upgrade I wish I would have found
    # sooner" — nobody here used it, and none of the patterns above matched because
    # there is no "I found"/"I tried", only "I wish ... found".
    r"\bi\s+wish\b|\bwish\s+i\b|"
    r"\bshould\s+(have|'ve)\s+(bought|got|gotten|ordered|grabbed)\b|"
    r"\bfound\s+(this\s+)?sooner\b|"
    r"\bchanged\s+my\s+life\b|\bgame\s+changer\s+for\s+me\b)", re.I)


def fabrication_match(text: str) -> str:
    """Return the offending phrase if `text` claims first-hand use, else ""."""
    m = FABRICATED_EXPERIENCE.search(text or "")
    return m.group(0) if m else ""


# Amazon Associates Program Policies 2(t), read 2026-12-29: no customer reviews or star ratings, "in part or in
# whole", unless they come through Creators API / PA API (which we do not have). Covers social posts too.
RATING = re.compile(r"\b[1-5](?:\.\d)?\s*(?:\u2605|\u2b50|/\s*5\b|out of 5|[- ]?stars?\b)|\u2605|\u2b50|\bstar[- ]rat|"
                    r"\b\d[\d,.]*[kK]?\+?\s*(?:amazon |verified |customer |global )*(?:reviews?|ratings?)\b|\breviewers?\b|"
                    r"\b(?:customer|amazon) reviews?\b|\b(?:highly|top|best)[- ]rated\b", re.I)


# The same claims without a number: "owners report", "shoppers love", "what the reviews say", "most common complaint".
REVIEW_CLAIM = re.compile(r"\b(?:buyers|owners|shoppers|customers|purchasers|users)\s+(?:\w+ly\s+)?(?:report|say|note|mention|describe|"
                          r"flag|cite|complain|praise|rate|love|rave|agree|confirm)\w*\b|"
                          r"\breview (?:data|counts?|volume|patterns?|record|history)\b|"
                          r"\b(?:the|in|across|from|its|their|verified|combined|positive|negative)\s+(?:\w+\s+)?(?:reviews|ratings)\b|"
                          r"\b[\d,]+[- ](?:rating|review)\b|\b(?:star|average|lowest|highest|higher|lower)[- ]rat(?:ed|ings?)\b|"
                          r"\bcommon complaints?\b|\b[1-5]\.\d[- ]stars?\b", re.I)
_LOAD_RATING = re.compile(r"\b(?:weight|suction|noise|heat|load|energy|weatherproof|waterproof)[- ]ratings?\b", re.I)


def uses_reviews(text: str) -> str:
    """The offending phrase if `text` uses Amazon ratings or reviews in any form, else ""."""
    text = _LOAD_RATING.sub("", text or "")
    m = RATING.search(text) or REVIEW_CLAIM.search(text)
    return m.group(0) if m else ""


# Associates Program Policies 2(a): product prices only through Amazon's own links or its API. Any money amount, percent
# off, or price-movement claim counts here; a writer cannot be trusted to tell a product price from a contractor's quote.
PRICE = re.compile(r"\$\s?\d|\b\d[\d,.]*[ -]?(?:dollars?|bucks|cents?)\b|"
                   r"\b(?:five|ten|fifteen|twenty|thirty|forty|fifty|sixty|hundred)[- ]dollars?\b|"
                   r"\b\d+\s?% (?:off|below|cheaper|less than its)|"
                   r"\bprice (?:drops?|cuts?|history|tracking)\b|\bpriced (?:at|under|below)\b|\bon sale\b", re.I)


BAND = re.compile(r"\bunder \$\d{1,4}(?![\d.,]*\d)", re.I)


def uses_price(text: str) -> str:
    """The offending phrase if `text` states an exact price or price drop while brand.SHOW_PRICES is off, else "".
    "Under $20" passes while brand.SHOW_BANDS is on."""
    try:
        from brand import SHOW_BANDS, SHOW_PRICES
    except ImportError:           # brand needs PIL, which not every venv has
        SHOW_BANDS, SHOW_PRICES = True, False
    if SHOW_BANDS:
        text = BAND.sub("", text or "")
    m = None if SHOW_PRICES else PRICE.search(text or "")
    return m.group(0) if m else ""


def drop_review_sentences(text: str) -> str:
    """Site copy (blog posts, page descriptions): drop each sentence that uses ratings or reviews, keep the
    paragraphs, list items and prices. strip_ratings() below is the social version, which also scrubs prices."""
    return drop_sentences(text, uses_reviews)


def drop_sentences(text: str, bad) -> str:
    """Drop each sentence for which bad(sentence) is truthy; keep paragraphs and list items."""
    if not bad(text):
        return text
    lines = []
    for line in (text or "").split("\n"):
        if not bad(line):
            lines.append(line)
            continue
        keep = [p for p in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'*$])", line) if not bad(p)]
        if keep:
            lines.append(" ".join(keep))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def strip_ratings(text: str) -> str:
    """Drop every sentence or ' · ' part that uses Amazon ratings or reviews, and any price (brand.SHOW_PRICES)."""
    from brand import scrub_prices
    text = scrub_prices(text) if "$" in (text or "") else text
    if not RATING.search(text or ""):
        return text
    lines = []
    for line in text.split("\n"):
        keep = [p for p in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])", line) if not RATING.search(p)]
        lines.append(" ".join(keep) if keep else " · ".join(p for p in line.split(" · ") if not RATING.search(p)))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def generic_opener(text: str) -> str:
    """Return the matched stock-AI opener if `text` starts with one, else ""."""
    for pat in BANNED_OPENERS:
        m = re.match(pat, text or "", re.I)
        if m:
            return m.group(0).strip()
    return ""


def first_n_chars(text: str, n: int = 40) -> str:
    return text.strip()[:n].lower()


def check_script(script_path: Path) -> tuple[bool, list[str]]:
    """Return (is_valid, reasons_failed)."""
    try:
        data = json.loads(script_path.read_text())
    except Exception as e:
        return False, [f"unreadable JSON: {e}"]

    caption = data.get("caption", "")
    hashtags = data.get("hashtags", [])
    affiliate = data.get("affiliate_strategy") or {}
    primary_product = affiliate.get("primary_product", "")
    asin = (affiliate.get("amazon_asin") or "").strip().upper()

    reasons: list[str] = []

    # 0. ASIN-to-product canonical match (added 2026-05-14, post 2026-04-25 dead-ASIN incident).
    # If the ASIN is in our verified catalog, primary_product MUST contain one of
    # the canonical brand substrings. Catches the failure mode where registry edits
    # leave ASIN and product_name out of sync. Unknown ASINs are NOT auto-rejected
    # (the catalog is opt-in, not exhaustive) — they just bypass this check.
    if asin and asin in ASIN_CANONICAL_PRODUCT:
        expected_any = ASIN_CANONICAL_PRODUCT[asin]
        haystack = primary_product.lower()
        if not any(needle.lower() in haystack for needle in expected_any):
            reasons.append(
                f"ASIN/product mismatch: ASIN {asin} expects one of {expected_any} "
                f"in primary_product, got '{primary_product}'"
            )

    # 1. Banned openers
    head = first_n_chars(caption, 60)
    for pattern in BANNED_OPENERS:
        if re.search(pattern, head, re.IGNORECASE):
            reasons.append(f"banned opener (matches /{pattern}/)")
            break

    # 2. Hashtag count
    if len(hashtags) > 5:
        reasons.append(f"too many hashtags: {len(hashtags)} (max 5)")

    # 3. Banned hashtags
    banned_found = [h for h in hashtags if h.lower().strip() in BANNED_HASHTAGS]
    if banned_found:
        reasons.append(f"banned hashtags: {banned_found}")

    # 4. Product named before line 3
    if primary_product:
        # The first word of an Amazon title is often a size or colour ("Queen Size 4
        # Piece Sheet Set" -> "queen"), which appears in perfectly good copy and made
        # this rule reject captions that never named the product at all. Skip those and
        # use the first genuinely identifying word.
        GENERIC_HEAD = {
            "queen", "king", "twin", "full", "large", "small", "mini", "jumbo",
            "clear", "white", "black", "grey", "gray", "blue", "green", "beige",
            "set", "pack", "piece", "premium", "luxury", "soft", "heavy", "deep",
            "adjustable", "reusable", "waterproof", "rustproof", "decorative",
        }
        words = [w.lower() for w in primary_product.split()]
        product_keyword = next(
            (w for w in words if len(w) > 3 and w not in GENERIC_HEAD), "")
        if product_keyword:
            lines = caption.split("\n")
            # lines[:2] — the rule is "must be line 3+", so line 3 is ALLOWED. The old
            # lines[:3] checked line 3 too and rejected content the rule permits, which
            # blocked the bathroom/bedroom textiles that are our only proven sellers.
            for line_num, line in enumerate(lines[:2], start=1):
                if product_keyword in line.lower():
                    reasons.append(f"product '{primary_product}' named in line {line_num} (must be line 3+)")
                    break

    # 5. Too many exclamation marks
    excl_count = caption.count("!")
    if excl_count > 1:
        reasons.append(f"too many exclamation marks: {excl_count} (max 1)")

    # 6. Long ALL CAPS words
    caps_words = re.findall(r"\b[A-Z]{5,}\b", caption)
    if len(caps_words) > 1:
        reasons.append(f"too many ALL CAPS long words: {caps_words}")

    # 7. Missing falsifiable detail
    if not FALSIFIABLE_PATTERN.search(caption):
        reasons.append("no falsifiable detail (needs dimension / % / piece count)")

    # 8. Banned hype words
    for pattern in BANNED_HYPE_WORDS:
        if re.search(pattern, caption, re.IGNORECASE):
            reasons.append(f"banned hype word (matches /{pattern}/)")

    # 9. Missing comment-to-DM CTA (required for revenue funnel)
    if not DM_CTA_PATTERN.search(caption):
        reasons.append("missing comment-to-DM CTA ('comment KEYWORD and I'll DM you ...')")

    # --- fabricated experience -------------------------------------------------
    # Nobody at GHP owns or has used these products. Captions were shipping lines
    # like "Three weeks ago this cabinet was where things went to die" and "I added a
    # Simple Houseware 2-tier basket" — invented anecdotes presented as lived
    # experience. It is dishonest to readers, it is what Google's helpful-content
    # rules penalise, and the FTC treats an endorsement as a claim about real use.
    # Same ban already enforced on the blog and in promote_vetted; enforce it here so
    # no path can ship it.
    # Broadened 2026-08-28. The first pattern only caught "I added/bought/tried" and
    # "my kitchen", so it let through "I avoided opening this cabinet for two whole years"
    # and "I had four years of bottles falling on my feet" — the same invented experience
    # in different grammar. Any first-person claim about living with the product is out.
    fabricated = FABRICATED_EXPERIENCE.search(caption)
    if fabricated:
        reasons.append(
            f"fabricated first-hand experience: {fabricated.group(0)!r} — we do not own "
            f"or use these products; write from listed specs, dimensions and materials")

    return len(reasons) == 0, reasons


def remove_from_queue(script_path: Path):
    """Remove any post_queue entry referencing this script."""
    if not POST_QUEUE.exists():
        return
    queue = json.loads(POST_QUEUE.read_text())
    rel = str(script_path.relative_to(ROOT))
    filtered = [entry for entry in queue if entry.get("script_path") != rel]
    if len(filtered) != len(queue):
        POST_QUEUE.write_text(json.dumps(filtered, indent=2))


def main():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    # Only gate today's scripts — earlier days are already in production
    scripts = sorted(SCRIPT_DIR.glob(f"reel-{today}-*.json"))
    if not scripts:
        print(f"[quality-gate] No scripts for {today} to review.")
        return

    passed, failed = 0, 0
    for s in scripts:
        ok, reasons = check_script(s)
        if ok:
            print(f"  PASS  {s.name}")
            passed += 1
        else:
            print(f"  FAIL  {s.name}")
            for r in reasons:
                print(f"        - {r}")
            # Move to review queue
            dest = REVIEW_QUEUE / s.name
            shutil.move(str(s), str(dest))
            remove_from_queue(s)
            # Write reasons alongside
            (REVIEW_QUEUE / f"{s.stem}.reasons.txt").write_text(
                "\n".join(reasons) + f"\n\nReviewed: {datetime.now(timezone.utc).isoformat()}\n"
            )
            failed += 1

    print(f"[quality-gate] {passed} passed, {failed} rejected to {REVIEW_QUEUE.relative_to(ROOT)}")


if __name__ == "__main__":
    main()

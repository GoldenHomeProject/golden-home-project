#!/usr/bin/env python3
"""Drain social/pinterest_queue.json -> publish pins on Pinterest via the Pi's
persistent Chromium profile (Playwright). Sister to send_ig_dm.py: same launch
shape, same persistent profile dir, so Pinterest sees consistent device state.

STATUS: live since 2026-06; image pins use /pin-creation-tool/ (Amazon product tag +
Tagged topics) since 2026-12-12, falling back to /pin-builder/ on any pre-publish failure.
The selectors below target Pinterest's web pin-builder as of 2026-05 but WILL
likely need first-run adjustment (the IG comment-bot needed the same — see
commit 002a4bc). Run with --dry first, watch the run, fix selectors, THEN wire
the cron. Do NOT schedule this until one real --no-dry pin has been verified
in the account.

OWNER ACTION REQUIRED (one-time, I cannot do this — account creation is off
limits to the agent):
  1. Create a Pinterest *business* account for Golden Home Project.
  2. On the Pi, log into it once in the persistent profile:
       chromium --user-data-dir=~/.config/ghp-chromium  (then sign in)
  3. Create the boards named in pinterest_queue.json (or let the script pick
     an existing board on first run).

Usage (on Pi):
    xvfb-run -a ~/.ghp-engagement/venv/bin/python automation/post_pinterest.py --max 2 --dry
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from content_quality_gate import strip_ratings
import random
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from category_identity import dead_season_hit  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
QUEUE_PATH = REPO_ROOT / "social" / "pinterest_queue.json"
LOG_PATH = REPO_ROOT / "social" / "pinterest_post_log.json"
# Out-of-repo ledger of everything ever published. The repo copies of the
# queue/log get clobbered by the daily-loop/daily-strategy `git reset --hard
# origin/main` (see reflog 2026-06-07..10), which wiped posted=True flags and
# made this poster re-publish the same 4 pins ~28 times. The ledger lives
# outside the repo so no git operation can erase it; it is the source of
# truth for "already posted" and for the daily cap.
LEDGER_PATH = Path.home() / ".ghp-engagement" / "pinterest_posted_ledger.json"
PROFILE_DIR = Path.home() / ".config" / "ghp-chromium"
# Playwright's bundled Chromium, not /usr/bin/chromium (v142). On 2026-09-30 a one-off
# script opened the shared ghp-chromium profile with the bundled build (v149), which
# upgraded the profile; v142 then crashed on launch (Trace/breakpoint trap) and every
# job on this profile stopped. Profiles only migrate forward, so every user of the
# profile must use the same (newest) build. None = Playwright's own bundled binary.
CHROMIUM_BIN = None
# Video pins need a browser that can decode H.264: Pinterest checks the upload with the
# browser's own player, and Playwright's bundled Chromium ships without proprietary codecs
# (canPlayType('avc1') == '' vs 'probably' for Debian's /usr/bin/chromium, 2026-10-02).
# The main profile was migrated to v149 and can't be opened by v142, so video posting
# uses its own profile, signed in to Pinterest once by the owner:
#     automation/run_pinterest_video_login.sh   (then sign in via Raspberry Pi Connect)
SYSTEM_CHROMIUM = "/usr/bin/chromium"
VIDEO_PROFILE_DIR = Path.home() / ".config" / "ghp-chromium-video"
# Old builder (fallback): in 2026-06 /pin-creation-tool/ rendered a layout that
# lacks the title field and publish button (board-dropdown-save-button count 0).
PIN_BUILDER_URL = "https://www.pinterest.com/pin-builder/"
# 2026-12-12: the newer tool now has title/publish AND the two things the old builder lacks:
# Amazon product tags (Pinterest's Amazon Storefront link applies our affiliate ID to a
# tagged product: a shoppable pin) and Tagged topics. Image pins try it first; any failure
# before Publish falls back to the old builder above, so posting never stops on it.
CREATION_TOOL_URL = "https://www.pinterest.com/pin-creation-tool/"
SHOT_DIR = Path.home() / ".ghp-engagement" / "pin_shots"

# Pinterest tolerates more posting than IG, but a brand-new account should
# ramp slowly to avoid spam flags. Keep this low for the first weeks.
DAILY_DEFAULT = 2


def load_json(p: Path, default):
    if p.exists():
        try:
            return json.loads(p.read_text())
        except Exception:
            return default
    return default


def save_queue(q) -> None:
    QUEUE_PATH.write_text(json.dumps(q, indent=2))


def log_event(action: str, pin_id: str, **extra) -> None:
    log = load_json(LOG_PATH, {"events": []})
    e = {"ts": dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
         "action": action, "pin_id": pin_id}
    e.update(extra)
    log["events"].append(e)
    LOG_PATH.write_text(json.dumps(log, indent=2))


def jitter(lo: float, hi: float) -> None:
    time.sleep(random.uniform(lo, hi))


def load_ledger() -> dict:
    return load_json(LEDGER_PATH, {"posted": []})


def ledger_record(pin: dict) -> None:
    led = load_ledger()
    led["posted"].append({
        "ts": dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "pin_id": pin["id"],
        "asin": pin.get("asin", ""),
    })
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    LEDGER_PATH.write_text(json.dumps(led, indent=2))


def git_sync_state() -> None:
    """Best-effort: commit+push the queue/log so posted flags survive the
    daily `git reset --hard origin/main` jobs. The ledger protects against
    duplicates even when this fails (offline, push race, rebase conflict)."""
    import subprocess
    def run(*args):
        return subprocess.run(["git", "-C", str(REPO_ROOT), *args],
                              capture_output=True, text=True, timeout=120)
    try:
        run("add", str(QUEUE_PATH), str(LOG_PATH))
        c = run("commit", "-m", "pinterest: persist posted state [poster]")
        if c.returncode != 0:
            return  # nothing to commit
        run("pull", "--rebase", "--autostash", "--quiet", "origin", "main")
        p = run("push", "--quiet", "origin", "main")
        if p.returncode != 0:
            print(f"[pinterest] state push failed (ledger still protects): {p.stderr.strip()[:200]}")
    except Exception as e:
        print(f"[pinterest] git_sync_state error (non-fatal): {e}")


def posted_today(log: dict) -> int:
    # Count from BOTH the repo log and the out-of-repo ledger; the repo log
    # gets wiped by the daily reset jobs, which used to break the daily cap.
    # The day is the Pi's LOCAL day (America/New_York), not UTC. The 21:15 run lands at
    # ~01:15Z, i.e. "tomorrow" in UTC, so it used up the next morning's cap and the 09:40
    # run posted nothing — every pin went out in the evening (found 2026-10-03).
    today = dt.datetime.now().date()

    def _local_day(ts: str):
        try:
            return dt.datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S").replace(
                tzinfo=dt.timezone.utc).astimezone().date()
        except ValueError:
            return None
    from_log = sum(1 for e in log.get("events", [])
                   if e.get("action") == "pin_published" and _local_day(e.get("ts", "")) == today)
    from_ledger = sum(1 for e in load_ledger().get("posted", [])
                      if _local_day(e.get("ts", "")) == today)
    return max(from_log, from_ledger)


def detect_login_wall(page) -> bool:
    # Only trust a URL-based redirect. The pin builder shows an inline email
    # field even when logged in, so element-presence checks false-positive.
    return "/login" in page.url or "/signup" in page.url


def detect_block(page) -> bool:
    try:
        body = page.locator("body").inner_text(timeout=2000).lower()
    except Exception:
        return False
    return any(n in body for n in (
        "you've been blocked", "try again later", "unusual activity",
        "temporarily", "spam"))


def publish_pin(pin: dict, dry: bool) -> str:
    from playwright.sync_api import sync_playwright

    # Accept either key. generate_collage_pins wrote "image" while every other
    # producer writes "image_path", and pin["image_path"] raised KeyError — which did
    # not just skip the collage, it killed the whole posting run, so a single collage
    # sitting in the queue stopped every other pin from going out too. A malformed
    # entry must cost one pin, never the run.
    rel = pin.get("image_path") or pin.get("image")
    if not rel:
        print(f"  [skip] {pin.get('id')} has no image path ({sorted(pin)})")
        return "missing_image"
    img = REPO_ROOT / rel
    if not img.exists():
        return "missing_image"

    with sync_playwright() as p:
        video = str(img).endswith(".mp4")
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(VIDEO_PROFILE_DIR if video else PROFILE_DIR),
            executable_path=SYSTEM_CHROMIUM if video else CHROMIUM_BIN,
            headless=False,  # xvfb-run provides the display
            viewport={"width": 1280, "height": 900},
            locale="en-US",
        )
        page = ctx.new_page()
        try:
            page.goto(PIN_BUILDER_URL, wait_until="domcontentloaded", timeout=25000)
        except Exception as e:
            ctx.close()
            return f"error:goto:{e}"
        jitter(3, 5)

        if detect_login_wall(page):
            ctx.close()
            # The video profile is optional: if it isn't signed in, the caller posts
            # the still instead of stopping the whole run.
            return "upload_failed:video_profile_not_signed_in" if video else "login_wall"
        if detect_block(page):
            log_event("blocked", pin["id"], where="builder")
            ctx.close()
            return "blocked"

        # --- file upload: Pinterest builder uses a hidden <input type=file> ---
        try:
            page.set_input_files("input[type='file']", str(img), timeout=10000)
        except Exception as e:
            ctx.close()
            return f"upload_failed:{e}"
        jitter(3, 6)

        # Pinterest's "New! Media library" tooltip sits over the upload card; dismiss it.
        try:
            if page.get_by_role("button", name="Got it").count():
                page.get_by_role("button", name="Got it").first.click()
                jitter(0.5, 1.0)
        except Exception:
            pass

        # Video pins upload, then Pinterest transcodes before the form is usable.
        # Wait until the title field is ready and no upload/processing notice remains.
        if pin.get("media") == "video" or str(img).endswith(".mp4"):
            ready = False
            for _ in range(36):                      # up to ~3 minutes
                try:
                    busy = page.get_by_text(re.compile(r"uploading|processing", re.I)).count()
                    title_ok = page.locator("textarea[id^='pin-draft-title']").first.is_visible()
                except Exception:
                    busy, title_ok = 1, False
                # Pinterest checks the codec with the BROWSER's own decoder. A browser
                # without H.264 (Playwright's bundled Chromium) gets "This video isn't
                # encoded in H.264 or H.265" while the title field looks ready.
                if page.get_by_text(re.compile(r"isn.t encoded in H\.264", re.I)).count():
                    ctx.close()
                    return "upload_failed:codec"
                try:
                    loaded = page.locator("video").count() > 0
                except Exception:
                    loaded = False
                if title_ok and not busy and loaded:
                    ready = True
                    break
                time.sleep(5)
            if not ready:
                ctx.close()
                return "video_not_ready"
            jitter(2, 4)

        # First-run onboarding tour ("Great Pins made easy") overlays the
        # builder and silently swallows the publish click. Dismiss it.
        try:
            if page.get_by_text("Great Pins made easy").count():
                page.keyboard.press("Escape")
                jitter(1, 2)
        except Exception:
            pass

        # --- title / description / link fields ---
        # IDs carry a per-draft UUID suffix (pin-draft-title-<uuid>), so match
        # by prefix. Description is a contenteditable div, not a textarea.
        def fill(selectors: list[str], value: str) -> bool:
            for sel in selectors:
                try:
                    loc = page.locator(sel).first
                    if loc.count() and loc.is_visible(timeout=1500):
                        loc.click()
                        loc.fill(value)
                        return True
                except Exception:
                    continue
            return False

        fill(["textarea[id^='pin-draft-title']", "textarea[placeholder*='title' i]"],
             strip_ratings(pin["title"]))
        jitter(0.5, 1.2)
        fill(["div[contenteditable='true'][aria-label*='Pin is' i]",
              "div[contenteditable='true'][aria-label*='Tell everyone' i]",
              "div[contenteditable='true']"], strip_ratings(pin["description"]))
        jitter(0.5, 1.2)
        fill(["textarea[id^='pin-draft-link']",
              "textarea[placeholder*='destination' i]",
              "input[placeholder*='link' i]"], pin["link"])
        jitter(1, 2)

        if dry:
            print(f"[DRY] would publish {pin['id']} -> board {pin['board']!r}")
            ctx.close()
            return "dry_run_ok"

        # --- publish to the target board ---
        # The red "Publish" button (board-dropdown-save-button) publishes to the
        # board shown in the dropdown. Switch boards first only when the
        # pre-selected one isn't our target (clicking a board row selects it and
        # closes the dropdown), then click the main Publish button.
        # A pin's target board may not exist on the account yet (the generator's
        # BOARD_MAP can name boards we never created — this stranded 6 days of
        # pins, 2026-06-10..16). A missing board must NEVER block a post: fall
        # back to the always-present catch-all board instead of failing.
        FALLBACK_BOARD = "Home Organization Finds"
        board = pin["board"]
        save_btn = page.locator("[data-test-id='board-dropdown-save-button']").first
        select_btn = page.locator("[data-test-id='board-dropdown-select-button']").first
        try:
            current = select_btn.inner_text(timeout=2000)
        except Exception:
            current = ""

        def _pick_board(target: str) -> None:
            select_btn.click()
            jitter(1.5, 2.5)
            row = page.locator(f"[data-test-id='board-row-{target}']").first
            row.wait_for(state="visible", timeout=4000)
            row.click()
            jitter(2, 3)

        if board not in current:
            try:
                _pick_board(board)
            except Exception:
                log_event("board_fallback", pin["id"], wanted=board, used=FALLBACK_BOARD)
                try:
                    page.keyboard.press("Escape")  # close the half-open dropdown
                    jitter(0.5, 1.0)
                    _pick_board(FALLBACK_BOARD)
                except Exception:
                    ctx.close()
                    return f"board_select_failed:{board}"
        try:
            save_btn.click(timeout=8000)
        except Exception:
            ctx.close()
            return "no_publish_button"
        jitter(4, 7)

        if detect_block(page):
            log_event("blocked", pin["id"], where="after_publish")
            ctx.close()
            return "blocked_after_publish"

        # Confirm the publish landed instead of trusting the click. On success
        # Pinterest shows a "You created a Pin!" modal with a "See your Pin" CTA.
        confirmed = False
        try:
            page.wait_for_selector(
                "text=/you created a pin|see your pin|your pin has been/i",
                # A video pin is still spinning after 20 s; closing the browser then
                # cancels the publish (2026-10-02: two video attempts lost this way).
                timeout=90000 if video else 12000)
            confirmed = True
        except Exception:
            confirmed = False

        if not confirmed:
            log_event("publish_unconfirmed", pin["id"], board=board, link=pin["link"])
            ctx.close()
            return "publish_unconfirmed"

        log_event("pin_published", pin["id"], board=board, link=pin["link"])
        ctx.close()
        return "published"


# Formats whose picture shows exactly one product: that product gets an Amazon tag
# ("make sure products you add match items in your image").
SINGLE_PRODUCT = (None, "", "problem_fix", "howto", "mistakes", "size_guide")


def _topics_for(pin: dict) -> list[str]:
    """Phrases to look up as Tagged topics: the pin title's search phrase (before the
    colon, "Small Bathroom Storage Ideas: ...") and the board name, minus filler words.
    Pinterest's suggestion is only taken if it shares a real word with the phrase."""
    out = []
    for raw in ((pin.get("title") or "").split(":")[0] if ":" in (pin.get("title") or "") else "",
                pin.get("board") or ""):
        b = re.sub(r"\b(ideas|finds|for the home|for adults|under \$?\d+|amazon)\b", "", raw, flags=re.I)
        b = re.sub(r"\s+", " ", b).strip(" -:$")
        # the full phrase, then its first two words ("Travel Tumbler with Handle and
        # Straw" has no topic; "Travel Tumbler" may)
        for cand in (b, " ".join(b.split()[:2])):
            if len(cand.split()) >= 2 and cand.lower() not in [o.lower() for o in out]:
                out.append(cand)
    return out[:3]


def _same_topic(phrase: str, suggestion: str) -> bool:
    words = lambda s: {w for w in re.findall(r"[a-z]+", s.lower()) if len(w) > 3}
    return bool(words(phrase) & words(suggestion))


def publish_pin_new(pin: dict, dry: bool) -> str:
    """Publish an IMAGE pin through /pin-creation-tool/ with an Amazon product tag and a
    Tagged topic. Returns 'published' / 'publish_unconfirmed' / 'dry_run_ok' /
    'login_wall' / 'blocked...' or 'new_ui:<step>' for anything that failed BEFORE the
    Publish click (the caller then uses the old builder)."""
    from playwright.sync_api import sync_playwright
    rel = pin.get("image_path") or pin.get("image")
    img = REPO_ROOT / rel if rel else None
    if not img or not img.exists() or str(img).endswith(".mp4"):
        return "new_ui:not_an_image"
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR), executable_path=CHROMIUM_BIN, headless=False,
            viewport={"width": 1280, "height": 900}, locale="en-US")
        page = ctx.new_page()

        def shot(tag: str) -> None:
            try:
                page.screenshot(path=str(SHOT_DIR / f"{pin['id']}-{tag}.png"))
            except Exception:
                pass

        def fail(step: str) -> str:
            shot(f"fail-{step}")
            ctx.close()
            return f"new_ui:{step}"

        try:
            page.goto(CREATION_TOOL_URL, wait_until="domcontentloaded", timeout=30000)
        except Exception:
            return fail("goto")
        jitter(4, 6)
        if detect_login_wall(page):
            ctx.close()
            return "login_wall"
        if detect_block(page):
            log_event("blocked", pin["id"], where="creation_tool")
            ctx.close()
            return "blocked"
        try:
            page.set_input_files("input[type='file']", str(img), timeout=10000)
            page.locator("#storyboard-selector-title").wait_for(state="visible", timeout=30000)
        except Exception:
            return fail("upload")
        jitter(3, 5)
        for name in ("Got it", "Dismiss"):
            try:
                if page.get_by_role("button", name=name).count():
                    page.get_by_role("button", name=name).first.click()
                    jitter(0.5, 1)
            except Exception:
                pass
        try:
            page.locator("#storyboard-selector-title").fill(strip_ratings(pin["title"]))
            jitter(0.5, 1.2)
            d = page.locator("[data-test-id='storyboard-description-field-container'] "
                             "[contenteditable='true']").first
            d.click()
            d.fill(strip_ratings(pin["description"]))
            jitter(0.5, 1.2)
            page.locator("#WebsiteField").fill(pin["link"])
            jitter(1, 2)
        except Exception:
            return fail("fields")

        # Board: open the picker, search, click the exact board (catch-all if it is missing).
        board = pin["board"]
        sel = page.locator("[data-test-id='board-dropdown-select-button']").first

        def pick(target: str) -> bool:
            try:
                sel.click()
                jitter(1.5, 2.5)
                page.keyboard.type(target[:30], delay=40)
                jitter(2, 3)
                page.get_by_text(target, exact=True).last.click(timeout=5000)
                jitter(1, 2)
                return target in sel.inner_text(timeout=3000)
            except Exception:
                page.keyboard.press("Escape")
                return False

        if board not in (sel.inner_text() if sel.count() else ""):
            if not pick(board):
                log_event("board_fallback", pin["id"], wanted=board, used="Home Organization Finds")
                board = "Home Organization Finds"
                if not pick(board):
                    return fail("board")

        # Tagged topics: Pinterest's first suggestion for each phrase. Never fatal.
        topics = []
        for t in _topics_for(pin):
            if len(topics) >= 2:
                break
            try:
                box = page.locator("#combobox-storyboard-interest-tags")
                box.scroll_into_view_if_needed()
                box.click()
                box.type(t, delay=50)
                jitter(2.5, 3.5)
                opt = page.locator("[role='option']").first
                if opt.count() and _same_topic(t, opt.inner_text()):
                    topics.append(opt.inner_text().strip())
                    opt.click()
                    jitter(1, 1.5)
                else:
                    box.fill("")
                    page.keyboard.press("Escape")
            except Exception:
                page.keyboard.press("Escape")

        # Amazon product tag: search the ASIN, take the result. Never fatal, but logged.
        tagged = False
        if pin.get("asin") and pin.get("format") in SINGLE_PRODUCT:
            try:
                page.locator("[data-test-id='add-product-tags-button']").click(timeout=5000)
                jitter(2, 3)
                page.get_by_text("Amazon", exact=True).last.click()
                jitter(1, 1.5)
                s = page.get_by_placeholder("Search product Pins").first
                s.fill(pin["asin"])
                page.keyboard.press("Enter")
                jitter(4, 6)
                res = page.get_by_text(re.compile(r"^Sold by ")).first
                if res.count():
                    res.click()
                    jitter(2, 3)
                    tagged = page.locator("[data-test-id='add-product-tags-button']").count() == 0
                if not tagged:
                    page.keyboard.press("Escape")
            except Exception:
                page.keyboard.press("Escape")
        # Pinterest's own answer to NY's synthetic-performer law: "Mark as AI-Modified", then
        # "This Pin includes an AI-generated person or voice". No switch, no post (2027-01-02).
        if pin.get("ai_person"):
            try:
                who = page.locator("input[id*='ai-disclosure'][id$='synthetic-performer']").first
                main_sw = page.locator("input[id*='ai-disclosure']:not([id$='synthetic-performer'])").first
                for sw in (main_sw, who):
                    sw.scroll_into_view_if_needed(timeout=8000)
                    if not sw.is_checked():
                        sw.click(force=True, timeout=8000)
                        jitter(1, 2)
                if not (main_sw.is_checked() and who.is_checked()):
                    raise RuntimeError("switch stayed off")
                print(f"  [new-ui] {pin['id']}: AI-generated person disclosed")
            except Exception as e:  # noqa: BLE001
                print(f"  [new-ui] {pin['id']}: AI switch: {str(e)[:120]}")
                return fail("ai_disclosure")
        shot("ready")
        print(f"  [new-ui] {pin['id']}: board={board!r} topics={topics} amazon_tag={tagged}")
        if dry:
            ctx.close()   # leaves a private draft (they expire after 30 days)
            return "dry_run_ok"

        try:
            page.locator("[data-test-id='storyboard-creation-nav-done']").first.click(timeout=8000)
        except Exception:
            return fail("publish_button")
        jitter(5, 8)
        if detect_block(page):
            log_event("blocked", pin["id"], where="after_publish_new")
            ctx.close()
            return "blocked_after_publish"
        # Verified 2026-12-12: on success the tool shows no toast; it resets to an empty
        # "Upload your media" form (the published draft leaves). Checking the title text
        # gave a false "unconfirmed" when an older draft had the same title.
        confirmed = False
        for _ in range(10):
            try:
                if (page.get_by_text("Upload your media").first.is_visible()
                        or page.get_by_text(re.compile(
                            r"you created a pin|see your pin|your pin has been", re.I)).count()):
                    confirmed = True
                    break
            except Exception:
                pass
            time.sleep(2)
        shot("after")
        if not confirmed:
            log_event("publish_unconfirmed", pin["id"], board=board, link=pin["link"], ui="new")
            ctx.close()
            return "publish_unconfirmed"
        log_event("pin_published", pin["id"], board=board, link=pin["link"], ui="new",
                  amazon_tag=tagged, topics=topics)
        ctx.close()
        return "published"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=DAILY_DEFAULT)
    ap.add_argument("--dry", action="store_true", default=True,
                    help="dry run (default True until first verified post)")
    ap.add_argument("--no-dry", dest="dry", action="store_false")
    args = ap.parse_args()

    queue = load_json(QUEUE_PATH, [])
    log = load_json(LOG_PATH, {"events": []})
    remaining = max(0, args.max - posted_today(log))
    led = load_ledger()
    led_ids = {e.get("pin_id") for e in led.get("posted", [])}
    led_asins = {e.get("asin") for e in led.get("posted", []) if e.get("asin")}
    # No product twice in 30 days, whatever the angle (gift, recharted, how-to): the same
    # ASIN went out 3-4 times in five weeks, and repetitive pins are a low-quality signal
    # (distribution fell to ~0 from Oct 9, 2026). Collages are multi-product, so exempt.
    _cut = (dt.datetime.utcnow() - dt.timedelta(days=30)).strftime("%Y-%m-%d")
    _recent_asins = {e.get("asin") for e in led.get("posted", [])
                     if e.get("asin") and str(e.get("ts", "")) >= _cut}
    def _is_drop(pin):
        return "Price drop" in (pin.get("title") or "")

    # How-to pins (2026-10-19) are the other high-save format: a new angle on a product,
    # so like collages they may post even if that product was pinned before.
    def _is_collage(pin):
        return pin.get("format") in ("collage", "howto", "problem_fix", "versus", "mistakes",
                                     "size_guide", "room_cart", "checklist", "gift_guide", "deals",
                                     "reel_v2")

    # A gift pin is a new angle on a product, aimed at a different search ("gifts
    # under $25"), so it may post even if the product was pinned before. One per
    # product: the generator only ever builds one, and the per-pin-id ledger check
    # stops it posting twice.
    def _is_gift(pin):
        return bool(pin.get("gift_key")) or str(pin.get("id", "")).endswith("-gift")

    # The off-niche block was only ever applied when GENERATING pins, so entries that
    # entered the queue before it existed kept publishing. On 2026-09-14 this account
    # pinned a Bluey kids' water bottle, an Owala bottle and a stadium seat — all from
    # pin-2026-09-02 entries. Every one of those spends a daily pin slot and teaches
    # Pinterest to show us to the wrong audience, which is the opposite of what the
    # slots are for. Filtering at generation but not at posting is the same mistake as
    # a guard that refuses new bad output while leaving the old bad output live.
    try:
        _themes = json.loads((Path(__file__).resolve().parent.parent
                              / "social" / "seasonal_themes.json").read_text())
        _BLOCK = tuple(t.lower() for t in (_themes.get("off_niche_block") or []))
    except (OSError, ValueError):
        _BLOCK = ()

    # Seasonal retirement was only ever applied when CHOOSING THEMES to generate
    # against, never to the copy we wrote and never at posting time. Three weeks after
    # move-in ended this account was still publishing "Shower Caddy for College Dorm";
    # 16 of 87 September posts mentioned dorm or college. A pin written in August for
    # an August search does not become correct just because it is still in the queue.
    def _dead_season(pin):
        blob = f"{pin.get('title','')} {pin.get('description','')}"
        hit = dead_season_hit(blob)
        if hit:
            print(f"  [skip] {pin.get('id')} out of season ({hit!r}) — "
                  f"{str(pin.get('title'))[:50]}")
        return bool(hit)

    def _off_niche(pin):
        blob = f"{pin.get('title','')} {pin.get('description','')}".lower()
        hit = next((b for b in _BLOCK if b in blob), None)
        if hit:
            print(f"  [skip] {pin.get('id')} off-niche ({hit!r}) — "
                  f"{str(pin.get('title'))[:52]}")
        return bool(hit)

    # The per-ASIN block exists so we never pin the same product twice. A VERIFIED price
    # drop is new information about that product, though, so it is allowed through — the
    # per-pin-id ledger check above still prevents posting the same drop twice.
    # `blocked` withdraws a queued pin without deleting it. Needed because the only
    # way to stop a bad pin used to be removing the entry, which loses the record of
    # what was built and why it was pulled. First use: a collage built before the
    # category-identity filter existed, titled "4 Storage Bin Picks Under $33" and
    # showing a water bottle, a Stanley tumbler and a lunch bag. The entry stays in the
    # queue carrying its blocked_reason; it simply never posts.
    pending = [p for p in queue
               if not p.get("posted")
               and not p.get("blocked")
               and not _off_niche(p)
               and not _dead_season(p)
               and p["id"] not in led_ids
               and (p.get("asin") not in led_asins
                    or _is_drop(p) or _is_collage(p) or _is_gift(p) or p.get("recharted"))
               and (p.get("format") in ("collage", "reel_v2") or p.get("asin") not in _recent_asins)
               # v2 reel pins (Ian-approved 2026-11-07) go out on their reel's day, not before
               and str(p.get("not_before") or "") <= dt.datetime.now().strftime("%Y-%m-%d")]
    # Only CURRENT content posts (Ian, 2026-12-15, all channels). Trending used to be a
    # sort band below, so once trending pins ran out the rest of the queue posted anyway.
    import trend_gate
    _stale = [p for p in pending if not trend_gate.is_current(p)[0]]
    if _stale:
        print(f"[pinterest] {len(_stale)} pending pin(s) not current today - held back "
              f"({trend_gate.chart_status()})")
        pending = [p for p in pending if p not in _stale]
    # Order by expected value, not by age.
    #   0. price drops    — highest buyer intent, and the freshest thing we know
    #   1. proven themes  — bathroom/bedroom textiles, the only products that have ever
    #                       produced revenue here (the 14 orders on Aug 24)
    #   2. everything else — the exploratory lane, which is how we find the next winner
    #
    # The queue is generated ahead of posting, so a strictly oldest-first queue put
    # today's deliberately-tuned pins ~4 days behind whatever happened to be generated
    # first. Python's sort is stable, so ordering within each band still follows the
    # generator's sequence — which is what keeps a room's pins arriving as a set.
    try:
        _themes = json.loads((REPO_ROOT / "social" / "proven_themes.json").read_text())
        _WORDS = tuple(w for t in (_themes.get("themes") or [])
                       for w in (t.get("words") or []))
    except Exception:
        _WORDS = ()

    # Products on Amazon's best-seller charts in the last 3 days. Ian, 2026-10-06: "make sure
    # you are putting out trending products". Only 4 of the 32 pins posted 9/29-10/6 were on
    # a current chart — the bands below favoured price drops and old proven themes, so a
    # product selling right now waited behind catalogue items from August.
    import glob as _glob
    _trend = set()
    for _f in sorted(_glob.glob(str(REPO_ROOT / "social" / "trending_picks_*.json")))[-3:]:
        try:
            _d = json.loads(Path(_f).read_text())
            _trend |= {p.get("asin") for p in (_d if isinstance(_d, list) else _d.get("picks", []))}
        except (OSError, ValueError):
            pass
    try:   # all-category chart scan (chart_scan.py, 2026-10-20)
        _cn = json.loads((REPO_ROOT / "social" / "chart_now.json").read_text())
        _trend |= {i.get("asin") for i in _cn.get("items", [])}
    except (OSError, ValueError):
        pass

    def _band(pin):
        trending = pin.get("asin") in _trend
        q4_gift = _is_gift(pin) and dt.date.today().month in (10, 11, 12)
        # Collages rank with price drops. Pinterest saves collage Pins ~2x more often
        # than single-product Pins, and saves are the only amplification this account
        # has — 205 impressions with 0 saves is what no amplification looks like. We
        # build at most one a day, so promoting them costs almost nothing.
        if _is_drop(pin) or _is_collage(pin):
            return 0
        # Selling right now AND a gift angle in gift season: the best pin we can post.
        if trending and q4_gift:
            return 0
        # Oct-Dec, gift searches are the highest-intent searches we can win; a product
        # on today's chart is the next best thing.
        # Trending beats a non-trending gift pin: 10/6-10/9 posted 12 gift pins and only 2
        # chart products, because gifts and trending shared a band and the gifts were
        # queued first.
        if trending:
            return 1
        if q4_gift:
            return 2
        blob = f"{pin.get('title','')} {pin.get('description','')} {pin.get('board','')}".lower()
        return 3 if (_WORDS and any(w in blob for w in _WORDS)) else 4

    # Newest first WITHIN a band (2026-11-05): FIFO left today's gift guide behind 44 pins
    # from late October. Pinterest rewards fresh pins, and chart status is checked today.
    pending.sort(key=lambda p: str(p.get("queued_at") or "") or str(p.get("id", "")), reverse=True)
    pending.sort(key=_band)
    print(f"[pinterest] {sum(1 for p in pending if p.get('asin') in _trend)} of "
          f"{len(pending)} pending pins are on this week's best-seller charts")
    if not pending:
        print("[pinterest] queue empty — nothing to post. Run pinterest_pipeline.py to refill.")
        return 0
    if remaining <= 0:
        print(f"[pinterest] daily cap ({args.max}) reached; {len(pending)} still pending.")
        return 0

    done = 0
    for pin in pending[:remaining]:
        result = "new_ui:video"
        if pin.get("media") != "video":
            result = publish_pin_new(pin, args.dry)
            if result.startswith("new_ui:") and pin.get("ai_person"):
                result = "ai_person_not_posted:" + result[7:]   # the old builder has no AI switch
            if result.startswith("new_ui:"):
                print(f"[pinterest] {pin['id']}: new tool failed at {result[7:]} — old builder")
                log_event("new_ui_fallback", pin["id"], step=result[7:])
        if result.startswith("new_ui:"):
            result = publish_pin(pin, args.dry)
        # A video pin that fails to upload or process goes out as its still image
        # instead of costing the slot. Never retried after a click that may have landed.
        if (pin.get("media") == "video" and pin.get("fallback_image_path")
                and result.startswith(("upload_failed", "video_not_ready", "missing_image"))):
            print(f"[pinterest] {pin['id']}: video {result.split(':')[0]} — posting the still")
            result = publish_pin(dict(pin, image_path=pin["fallback_image_path"],
                                      media="image"), args.dry)
        print(f"[pinterest] {pin['id']}: {result}")
        if result in ("published",):
            ledger_record(pin)  # FIRST: durable, git-proof record
            pin["posted"] = True
            pin["posted_at"] = dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
            save_queue(queue)
            git_sync_state()
            done += 1
            jitter(20, 45)  # space out real posts
        elif result == "dry_run_ok":
            done += 1
        elif result in ("login_wall",):
            print("  -> Pinterest not logged in on this profile. See OWNER ACTION in the header.")
            return 1
        elif result.startswith("blocked"):
            print("  -> stopping: Pinterest flagged activity. Back off and investigate.")
            return 1
        elif result == "publish_unconfirmed":
            # The click went through; the toast just wasn't seen. Assume it
            # IS live: a skipped pin costs one slot, a re-post costs another
            # spam-pattern duplicate on the account (the 2026-06 incident).
            ledger_record(pin)
            pin["posted"] = True
            pin["posted_at"] = dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
            pin["unconfirmed"] = True
            save_queue(queue)
            git_sync_state()
            print("  -> stopping: clicked publish but saw no success toast. "
                  "Marked posted (unconfirmed) to prevent duplicate re-posts; "
                  "verify on the profile.")
            return 1
    print(f"[pinterest] {done} pin(s) {'(dry)' if args.dry else 'published'}; "
          f"{len(pending) - (done if not args.dry else 0)} pending.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

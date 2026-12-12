#!/usr/bin/env python3
"""cc_content_links.py — which posted videos still need their link uploaded to a Creator
Connections campaign.

Every accepted campaign says: "A content link must be uploaded before campaign end date;
not doing so may result in forfeiting bonus commission payment." The upload itself is done
in Associates Central (Ian's Chrome, by the daily Claude task "ghp-cc-content-links");
this script only finds what is owed and records what was done.

  python3 automation/cc_content_links.py pending        # JSON list of links still to upload
  python3 automation/cc_content_links.py mark ASIN URL  # record one upload (then commit)

Posted videos come from automation/logs/gh_post_*.json (written by github_daily_poster):
the video filename carries the ASIN (motion-YYYYMMDD-<ASIN>.mp4).
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CC = ROOT / "social" / "creator_connections.json"
LOGS = ROOT / "automation" / "logs"
DETAIL = ("https://affiliate-program.amazon.com/p/connect/request?creatorId="
          "amzn1.creator.150f74ca-2b9b-490c-b2dd-1d0007aad3a1&adId=amzn1.campaign.{ad}"
          "&campaignId={cid}")


def posted_links(asin: str) -> list[dict]:
    out = []
    for f in sorted(LOGS.glob("gh_post_*.json")):
        try:
            log = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if asin not in str(log.get("video") or ""):
            continue
        if log.get("youtube"):
            out.append({"type": "Video", "url": f"https://www.youtube.com/shorts/{log['youtube']}",
                        "posted": log.get("date")})
        if log.get("facebook"):
            out.append({"type": "Video", "url": f"https://www.facebook.com/{log['facebook']}",
                        "posted": log.get("date")})
    return out


def pending() -> list[dict]:
    today = date.today().isoformat()
    todo = []
    for c in json.loads(CC.read_text()).get("campaigns", []):
        if c.get("ends", "") < today or not c.get("active_ad_id"):
            continue
        done = {u.get("url") for u in c.get("content_links_uploaded", [])}
        for p in posted_links(c["asin"]):
            if p["url"] not in done:
                todo.append({"asin": c["asin"], "brand": c.get("brand"), "ends": c.get("ends"),
                             "campaign_page": DETAIL.format(ad=c["active_ad_id"],
                                                           cid=c["campaign_id"]),
                             **p})
    return todo


def mark(asin: str, url: str) -> None:
    d = json.loads(CC.read_text())
    for c in d.get("campaigns", []):
        if c["asin"] == asin:
            c.setdefault("content_links_uploaded", []).append(
                {"url": url, "uploaded": date.today().isoformat()})
            CC.write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n")
            print(f"recorded {asin} {url}")
            return
    sys.exit(f"no campaign for {asin}")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "pending":
        print(json.dumps(pending(), indent=1))
    elif len(sys.argv) == 4 and sys.argv[1] == "mark":
        mark(sys.argv[2], sys.argv[3])
    else:
        sys.exit(__doc__)

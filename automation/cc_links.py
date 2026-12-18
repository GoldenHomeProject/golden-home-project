"""cc_links.py -- Amazon's own deeplinking short links for Creator Connections products.

Ian, 2026-12-18: "test the deeplinks on the campaign products".

Associates Central's "Get associate link" (short format) returns a link.amazon/... URL
that opens the Amazon app instead of the Instagram/Facebook/YouTube in-app browser
(Amazon claims up to 2.5x conversion), and its long target carries the campaign's
campaignId + linkCode=tr1 -- the attribution the campaign's bonus commission is built
on. Our generic /dp/?tag= links carry neither.

Each campaign product in social/creator_connections.json may hold `short_link` (made
via Associates Central, store tag goldenhomep0a-20). While the campaign runs every
channel uses it for that ASIN; once `ends` passes, callers fall back to their own link.
Generic links keep per-channel tracking IDs; these give that up for app-open +
campaign attribution. Compare campaign clicks/orders in Associates Central.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

CC = Path(__file__).resolve().parent.parent / "social" / "creator_connections.json"
_cache: dict | None = None


def _links(today: str) -> dict:
    global _cache
    if _cache is None:
        try:
            camps = json.loads(CC.read_text()).get("campaigns", [])
        except (OSError, json.JSONDecodeError):
            camps = []
        _cache = {c["asin"]: c for c in camps if c.get("asin") and c.get("short_link")}
    return {a: c["short_link"] for a, c in _cache.items() if str(c.get("ends", "")) >= today}


def campaign_link(asin: str | None, today: str | None = None) -> str | None:
    """Deeplink short URL for an ASIN in a running campaign, else None."""
    if not asin:
        return None
    return _links(today or date.today().isoformat()).get(asin.strip().upper())


if __name__ == "__main__":
    for a, u in sorted(_links(date.today().isoformat()).items()):
        print(a, u)

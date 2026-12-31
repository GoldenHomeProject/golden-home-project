#!/usr/bin/env python3
"""youtube_cleanup.py — find (and with --fix, repair) old video descriptions.

2026-12-30: old uploads carry links with goldenhomep06-20 (the closed account, pays nothing), exact
prices and star ratings that Amazon's Program Policies do not allow, and some first-person product
stories nobody lived. Runs in GitHub Actions (youtube-cleanup.yml), where the token lives.

  --audit        list every upload, write automation/logs/yt_audit.json
  --fix N        update up to N videos from social/yt_fixes.json {video id: {"title","description"}}
                 (50 quota units each of 10,000 a day; uploads use 1,600 each)
  --hide N       set up to N videos from social/yt_hide.json to private (Ian's yes, 2026-12-31).
                 Nothing is deleted; "public" in Studio brings one back. His own videos are never on it.
"""
import argparse
import json
import re
from pathlib import Path

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

ROOT = Path(__file__).resolve().parent.parent
AUDIT = ROOT / "automation" / "logs" / "yt_audit.json"
FIXES = ROOT / "social" / "yt_fixes.json"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yt-token", required=True)
    ap.add_argument("--audit", action="store_true")
    ap.add_argument("--fix", type=int, default=0)
    ap.add_argument("--hide", type=int, default=0)
    a = ap.parse_args()
    yt = build("youtube", "v3", credentials=Credentials.from_authorized_user_file(a.yt_token), cache_discovery=False)
    if a.audit:
        ch = yt.channels().list(part="contentDetails,snippet,statistics,brandingSettings", mine=True).execute()["items"][0]
        up = ch["contentDetails"]["relatedPlaylists"]["uploads"]
        ids, tok = [], None
        while True:
            r = yt.playlistItems().list(part="contentDetails", playlistId=up, maxResults=50, pageToken=tok).execute()
            ids += [i["contentDetails"]["videoId"] for i in r["items"]]
            tok = r.get("nextPageToken")
            if not tok:
                break
        vids = []
        for i in range(0, len(ids), 50):
            for v in yt.videos().list(part="snippet,statistics,status,contentDetails", id=",".join(ids[i:i + 50])).execute()["items"]:
                s = v["snippet"]
                vids.append({"id": v["id"], "published": s["publishedAt"], "title": s["title"], "description": s["description"],
                             "tags": s.get("tags", []), "views": int(v["statistics"].get("viewCount", 0)),
                             "privacy": v["status"]["privacyStatus"], "duration": v["contentDetails"]["duration"]})
        AUDIT.write_text(json.dumps({"channel": {"title": ch["snippet"]["title"], "description": ch["snippet"]["description"],
                                                 "stats": ch["statistics"]}, "videos": vids}, indent=1))
        print(f"[yt-cleanup] {len(vids)} videos listed")
    if a.fix:
        fixes = json.loads(FIXES.read_text())
        ch = fixes.get("_channel")
        if ch and not ch.get("done"):
            c = yt.channels().list(part="brandingSettings", mine=True).execute()["items"][0]
            b = c["brandingSettings"]
            b["channel"]["description"] = ch["description"]
            yt.channels().update(part="brandingSettings", body={"id": c["id"], "brandingSettings": {"channel": b["channel"]}}).execute()
            ch["done"] = "ok"
            print("[yt-cleanup] channel description updated")
        ban = fixes.get("_banner")
        if ban and not ban.get("done"):
            from googleapiclient.http import MediaFileUpload
            try:
                url = yt.channelBanners().insert(media_body=MediaFileUpload(str(ROOT / ban["file"]), mimetype="image/jpeg")).execute()["url"]
                c = yt.channels().list(part="brandingSettings", mine=True).execute()["items"][0]
                yt.channels().update(part="brandingSettings", body={"id": c["id"], "brandingSettings": {
                    "channel": c["brandingSettings"]["channel"], "image": {"bannerExternalUrl": url}}}).execute()
                ban["done"] = "ok"
                print("[yt-cleanup] banner updated")
            except Exception as e:  # noqa: BLE001
                print(f"[yt-cleanup] banner: {str(e)[:250]}")
        todo = sorted((k for k, f in fixes.items() if k[0] != "_" and not f.get("done")),
                      key=lambda k: (not fixes[k].get("own"), -fixes[k]["views"]))[:a.fix]
        ok = 0
        for k in todo:
            got = yt.videos().list(part="snippet", id=k).execute().get("items")
            if not got:
                fixes[k]["done"] = "gone"
                continue
            s = got[0]["snippet"]
            if s["description"] != fixes[k]["old_description"] or s["title"] != fixes[k]["old_title"]:
                fixes[k]["done"] = "changed since the audit, left alone"
                print(f"[yt-cleanup] {k}: changed since the audit, left alone")
                continue
            body = {x: s[x] for x in ("categoryId", "tags", "defaultLanguage", "defaultAudioLanguage") if x in s}
            body.update(title=fixes[k]["title"], description=fixes[k]["description"])
            try:
                yt.videos().update(part="snippet", body={"id": k, "snippet": body}).execute()
            except Exception as e:  # noqa: BLE001  out of daily quota, or one odd video: keep what is done
                print(f"[yt-cleanup] {k}: {str(e)[:200]}")
                if "quota" in str(e).lower():
                    break
                fixes[k]["done"] = "refused"
                continue
            fixes[k]["done"] = "ok"
            ok += 1
        FIXES.write_text(json.dumps(fixes, indent=1, ensure_ascii=False))
        print(f"[yt-cleanup] updated {ok}; {sum(1 for k, f in fixes.items() if k[0] != '_' and not f.get('done'))} left")
    if a.hide:
        hf = ROOT / "social" / "yt_hide.json"
        hid = json.loads(hf.read_text())
        ok = 0
        for k in [k for k, h in hid.items() if not h.get("done")][:a.hide]:
            got = yt.videos().list(part="status", id=k).execute().get("items")
            if not got:
                hid[k]["done"] = "gone"
                continue
            st = got[0]["status"]
            if st["privacyStatus"] == "private":
                hid[k]["done"] = "private"
                continue
            # keep every other setting: a status update resets what it does not name
            body = {x: st[x] for x in ("embeddable", "license", "publicStatsViewable", "selfDeclaredMadeForKids",
                                       "containsSyntheticMedia") if x in st}
            try:
                r = yt.videos().update(part="status", body={"id": k, "status": {**body, "privacyStatus": "private"}}).execute()
            except Exception as e:  # noqa: BLE001
                print(f"[yt-cleanup] hide {k}: {str(e)[:200]}")
                if "quota" in str(e).lower():
                    break
                hid[k]["done"] = "refused"
                continue
            if r["status"]["privacyStatus"] == "private":
                hid[k]["done"] = "private"
                ok += 1
        hf.write_text(json.dumps(hid, indent=1, ensure_ascii=False))
        print(f"[yt-cleanup] hid {ok}; {sum(1 for h in hid.values() if not h.get('done'))} left to hide")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

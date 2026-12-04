"""music_credit.py — the attribution line our CC BY 3.0 music beds require.

2026-12-04: new motion videos use public-domain beds (social/music/cc0) and are tagged
in the mp4, so they need no credit; older renders and reel_producer (v1) still do.

social/music/ holds two Broke For Free tracks (social/music/LICENSE.md). CC BY needs
credit wherever they are used; until 2026-12-03 no caption carried it. Every video
post that may carry one of our beds gets this line (Canva-made videos bring their own
audio and are skipped by the callers).
"""
CREDIT = "🎵 Music: \"Night Owl\" / \"Day Bird\" by Broke For Free (CC BY 3.0)"


def add(text: str) -> str:
    """Insert the credit before the hashtag block (or at the end). Idempotent."""
    if not text or "Broke For Free" in text:
        return text
    i = text.find("\n#")
    note = "\n\n" + CREDIT
    return text[:i] + note + text[i:] if i > 0 else text + note


CC0_TAG = "ghp_music=cc0"   # written into the mp4 comment by motion_post when the bed is CC0


def needed(video_path: str, local_file=None) -> bool:
    """False for Canva videos (own audio) and for renders tagged CC0 (social/music/cc0,
    public domain, from 2026-12-04). Anything else may carry the CC BY beds -> credit."""
    if "/canva/" in str(video_path) or str(video_path).startswith("canva/"):
        return False
    if local_file:
        import subprocess
        try:
            tags = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=comment",
                                   "-of", "csv=p=0", str(local_file)], capture_output=True,
                                  text=True, timeout=30).stdout
            if CC0_TAG in tags:
                return False
        except Exception:  # noqa: BLE001  (no ffprobe -> keep the credit, the safe side)
            pass
    return True

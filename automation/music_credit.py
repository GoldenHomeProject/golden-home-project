"""music_credit.py — the attribution line our CC BY 3.0 music beds require.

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


def needed(video_path: str) -> bool:
    return "/canva/" not in str(video_path) and not str(video_path).startswith("canva/")

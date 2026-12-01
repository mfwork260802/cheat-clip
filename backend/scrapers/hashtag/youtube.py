"""YouTube hashtag feed (youtube.com/hashtag/<tag>) via yt-dlp."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List

from backend.scrapers import youtube as yt
from backend.scrapers.hashtag.models import HashtagError, make_post


def _from_entry(e: Dict[str, Any]) -> Dict[str, Any]:
    row = yt.normalize_entry(e)
    return make_post(
        platform="youtube",
        id=row["id"],
        url=row["url"],
        type=row["type"],
        caption=row["title"],
        published_at=row["published_at"],
        username=e.get("uploader_id") or e.get("channel"),
        display_name=row["channel_name"],
        author_id=e.get("channel_id"),
        author_url=row["channel_url"],
        views=row["views"],
        duration_seconds=row["duration_seconds"],
        thumbnail=row["thumbnail"],
    )


def _from_video(v: Dict[str, Any]) -> Dict[str, Any]:
    ch = v["channel"]
    caption = "\n".join(x for x in (v.get("title"), v.get("description")) if x)
    return make_post(
        platform="youtube",
        id=v["id"],
        url=v["url"],
        type=v["type"],
        caption=caption,
        published_at=v["published_at"],
        username=ch.get("handle"),
        display_name=ch.get("name"),
        author_id=ch.get("id"),
        author_url=ch.get("url"),
        followers=ch.get("subscribers"),
        verified=ch.get("verified"),
        views=v["views"],
        likes=v["likes"],
        comments=v["comments"],
        duration_seconds=v["duration_seconds"],
        thumbnail=v["thumbnail"],
    )


def scrape(tag: str, limit: int = 50, enrich: bool = True, workers: int = 4) -> List[Dict[str, Any]]:
    """`enrich` opens every video for likes, comments, date and description
    (slower, one request per video). Without it only title and views are known."""
    try:
        info = yt._extract(f"https://www.youtube.com/hashtag/{tag}", extract_flat="in_playlist", playlistend=limit)
    except yt.ScrapeError as e:
        raise HashtagError(str(e), e.status) from e

    entries = [e for e in yt._entries(info) if e.get("id")][:limit]
    if not enrich:
        return [_from_entry(e) for e in entries]

    def one(e):
        try:
            return _from_video(yt.get_video(e["id"]))
        except yt.ScrapeError:
            return _from_entry(e)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return list(pool.map(one, entries))

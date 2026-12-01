"""YouTube scraper built on yt-dlp. Free: no API key and no quota.

Functions:
  get_video(url)                      full metadata of one video / short / live
  get_channel(url, tab, limit)        a channel's videos, shorts or streams
  get_playlist(url, limit)            the items of a playlist
  search(query, limit)                YouTube search results
  get_comments(url, limit, sort)      top-level comments of a video

Every function returns plain dicts. Network access goes through `_extract`, so
the normalisers can be tested without touching YouTube.

Command line:
  python -m backend.scrapers.youtube video  https://youtu.be/dQw4w9WgXcQ
  python -m backend.scrapers.youtube channel @GoogleDevelopers --limit 20 --csv out.csv
  python -m backend.scrapers.youtube search "podcast indonesia" --limit 10
  python -m backend.scrapers.youtube comments https://youtu.be/dQw4w9WgXcQ --limit 50
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

import yt_dlp

MAX_LIMIT = 500
CHANNEL_TABS = ("videos", "shorts", "streams")
COMMENT_SORTS = ("top", "new")


class ScrapeError(Exception):
    """Raised when YouTube cannot be scraped. `status` is a suggested HTTP status."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


# --------------------------------------------------------------------------- #
# Small TTL cache: repeated lookups of the same URL do not hit YouTube again.
# --------------------------------------------------------------------------- #
_CACHE: Dict[str, tuple] = {}
_CACHE_LOCK = threading.Lock()
_CACHE_MAX_ENTRIES = 256


def _cache_ttl() -> int:
    try:
        return max(0, int(os.environ.get("SCRAPE_CACHE_TTL_SECONDS", "600")))
    except ValueError:
        return 600


def _cached(key: str, producer):
    ttl = _cache_ttl()
    now = time.monotonic()
    if ttl:
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
            if hit and now - hit[0] < ttl:
                return hit[1]
    value = producer()
    if ttl:
        with _CACHE_LOCK:
            if len(_CACHE) >= _CACHE_MAX_ENTRIES:
                oldest = min(_CACHE, key=lambda k: _CACHE[k][0])
                _CACHE.pop(oldest, None)
            _CACHE[key] = (now, value)
    return value


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


# --------------------------------------------------------------------------- #
# yt-dlp access
# --------------------------------------------------------------------------- #
def _proxy() -> Optional[str]:
    try:
        from backend.utils.proxy import get_proxy_url
        return get_proxy_url()
    except Exception:
        return os.environ.get("PROXY_URL") or None


def _cookies_file() -> Optional[str]:
    try:
        from backend.config import get_effective_cookies_path
        path = get_effective_cookies_path()
        return str(path) if path else None
    except Exception:
        return None


def _extract(url: str, **opts: Any) -> Dict[str, Any]:
    """Runs yt-dlp without downloading and returns its info dict."""
    ydl_opts: Dict[str, Any] = {
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 15,
        "ignoreerrors": False,
    }
    proxy = _proxy()
    if proxy:
        ydl_opts["proxy"] = proxy
    cookies = _cookies_file()
    if cookies:
        ydl_opts["cookiefile"] = cookies
    ydl_opts.update(opts)

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as e:
        raise ScrapeError(_friendly_error(str(e))) from e
    if not info:
        raise ScrapeError("YouTube returned no data for this URL.", status=404)
    return ydl.sanitize_info(info)


def _friendly_error(raw: str) -> str:
    msg = re.sub(r"^ERROR:\s*", "", raw.strip())
    low = msg.lower()
    if "sign in to confirm" in low or "not a bot" in low:
        return "YouTube asked for a bot check. Add YouTube cookies (Cookies button) or use a proxy."
    if "private video" in low:
        return "This video is private."
    if "video unavailable" in low or "does not exist" in low or "404" in low:
        return "Video or channel not found."
    if "unable to connect" in low or "timed out" in low:
        return "Could not reach YouTube. Check the internet connection or the proxy."
    return msg[:300]


# --------------------------------------------------------------------------- #
# Input normalisation
# --------------------------------------------------------------------------- #
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")


def video_url(value: str) -> str:
    value = (value or "").strip()
    if not value:
        raise ScrapeError("A video URL or ID is required.", status=400)
    if _VIDEO_ID_RE.match(value):
        return f"https://www.youtube.com/watch?v={value}"
    if "youtube.com" in value or "youtu.be" in value:
        return value
    raise ScrapeError("That does not look like a YouTube video URL.", status=400)


def channel_url(value: str, tab: str = "videos") -> str:
    """Accepts @handle, a UC… channel ID or a channel URL and points it at a tab."""
    value = (value or "").strip().rstrip("/")
    if not value:
        raise ScrapeError("A channel URL, @handle or channel ID is required.", status=400)
    if tab not in CHANNEL_TABS:
        raise ScrapeError(f"tab must be one of {', '.join(CHANNEL_TABS)}.", status=400)

    if value.startswith("@"):
        base = f"https://www.youtube.com/{value}"
    elif _CHANNEL_ID_RE.match(value):
        base = f"https://www.youtube.com/channel/{value}"
    elif "youtube.com" in value:
        if not value.startswith("http"):
            value = "https://" + value
        base = re.sub(r"/(videos|shorts|streams|featured|playlists|community|about|live)$", "", value)
    else:
        raise ScrapeError("Use a channel URL, an @handle or a UC… channel ID.", status=400)
    return f"{base}/{tab}"


def _clamp(limit: int) -> int:
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 20
    return max(1, min(limit, MAX_LIMIT))


# --------------------------------------------------------------------------- #
# Normalisers (pure functions over yt-dlp info dicts)
# --------------------------------------------------------------------------- #
def _iso_date(upload_date: Optional[str], timestamp: Optional[float] = None) -> Optional[str]:
    if timestamp:
        try:
            return datetime.fromtimestamp(float(timestamp), tz=timezone.utc).isoformat()
        except (TypeError, ValueError, OSError):
            pass
    if upload_date and re.match(r"^\d{8}$", str(upload_date)):
        d = str(upload_date)
        return f"{d[:4]}-{d[4:6]}-{d[6:]}"
    return None


def _best_thumbnail(info: Dict[str, Any]) -> Optional[str]:
    thumbs = info.get("thumbnails") or []
    best = None
    best_area = -1
    for t in thumbs:
        url = t.get("url")
        if not url:
            continue
        area = (t.get("width") or 0) * (t.get("height") or 0)
        if area >= best_area:
            best, best_area = url, area
    return info.get("thumbnail") or best


def _content_type(info: Dict[str, Any]) -> str:
    url = info.get("url") or info.get("webpage_url") or ""
    if "/shorts/" in url:
        return "short"
    live = info.get("live_status")
    if live in ("is_live", "is_upcoming", "was_live", "post_live"):
        return "live"
    return "video"


def normalize_video(info: Dict[str, Any]) -> Dict[str, Any]:
    vid = info.get("id")
    views = info.get("view_count")
    likes = info.get("like_count")
    comments = info.get("comment_count")
    engagement = None
    if views:
        engagement = round(((likes or 0) + (comments or 0)) / views * 100, 2)
    return {
        "platform": "youtube",
        "id": vid,
        "url": info.get("webpage_url") or (f"https://www.youtube.com/watch?v={vid}" if vid else None),
        "type": _content_type(info),
        "title": info.get("title"),
        "description": info.get("description"),
        "published_at": _iso_date(info.get("upload_date"), info.get("timestamp")),
        "duration_seconds": info.get("duration"),
        "views": views,
        "likes": likes,
        "comments": comments,
        "engagement_rate_percent": engagement,
        "tags": info.get("tags") or [],
        "categories": info.get("categories") or [],
        "language": info.get("language"),
        "live_status": info.get("live_status"),
        "age_limit": info.get("age_limit"),
        "thumbnail": _best_thumbnail(info),
        "channel": {
            "id": info.get("channel_id"),
            "name": info.get("channel") or info.get("uploader"),
            "handle": info.get("uploader_id"),
            "url": info.get("channel_url") or info.get("uploader_url"),
            "subscribers": info.get("channel_follower_count"),
            "verified": info.get("channel_is_verified"),
        },
        "chapters": [
            {"title": c.get("title"), "start": c.get("start_time"), "end": c.get("end_time")}
            for c in (info.get("chapters") or [])
        ],
        "has_heatmap": bool(info.get("heatmap")),
    }


def normalize_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
    """A row from a flat listing (channel tab, playlist, search)."""
    vid = entry.get("id")
    url = entry.get("url") or ""
    if not url.startswith("http") and vid:
        url = f"https://www.youtube.com/watch?v={vid}"
    return {
        "id": vid,
        "url": url,
        "type": _content_type(entry),
        "title": entry.get("title"),
        "views": entry.get("view_count"),
        "duration_seconds": entry.get("duration"),
        "published_at": _iso_date(entry.get("upload_date"), entry.get("timestamp")),
        "channel_name": entry.get("channel") or entry.get("uploader"),
        "channel_url": entry.get("channel_url") or entry.get("uploader_url"),
        "thumbnail": _best_thumbnail(entry),
        "live_status": entry.get("live_status"),
    }


def _entries(info: Dict[str, Any]) -> Iterable[Dict[str, Any]]:
    for e in info.get("entries") or []:
        if not e:
            continue
        # A channel root can return nested tab playlists; flatten them.
        if e.get("_type") == "playlist" and e.get("entries"):
            yield from _entries(e)
        else:
            yield e


def normalize_listing(info: Dict[str, Any], limit: int) -> List[Dict[str, Any]]:
    rows = []
    for e in _entries(info):
        if e.get("ie_key") not in (None, "Youtube", "YoutubeTab") and not e.get("id"):
            continue
        rows.append(normalize_entry(e))
        if len(rows) >= limit:
            break
    return rows


def normalize_comment(c: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": c.get("id"),
        "author": c.get("author"),
        "author_id": c.get("author_id"),
        "author_url": c.get("author_url"),
        "text": c.get("text"),
        "likes": c.get("like_count"),
        "published_at": _iso_date(None, c.get("timestamp")),
        "published_text": c.get("_time_text"),
        "is_pinned": bool(c.get("is_pinned")),
        "is_by_uploader": bool(c.get("author_is_uploader")),
        "is_hearted": bool(c.get("is_favorited")),
        "parent": None if c.get("parent") in (None, "root") else c.get("parent"),
    }


def _summary(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    views = [r["views"] for r in rows if isinstance(r.get("views"), (int, float))]
    return {
        "count": len(rows),
        "total_views": sum(views) if views else None,
        "average_views": round(sum(views) / len(views)) if views else None,
        "max_views": max(views) if views else None,
    }


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def get_video(url: str) -> Dict[str, Any]:
    target = video_url(url)

    def run():
        info = _extract(target, extractor_args={"youtube": {"skip": ["dash", "hls"]}})
        return normalize_video(info)

    return _cached(f"video:{target}", run)


def get_channel(url: str, tab: str = "videos", limit: int = 30) -> Dict[str, Any]:
    target = channel_url(url, tab)
    limit = _clamp(limit)

    def run():
        info = _extract(target, extract_flat="in_playlist", playlistend=limit)
        rows = normalize_listing(info, limit)
        return {
            "platform": "youtube",
            "channel": {
                "id": info.get("channel_id") or info.get("id"),
                "name": info.get("channel") or info.get("uploader") or info.get("title"),
                "handle": info.get("uploader_id"),
                "url": info.get("channel_url") or info.get("uploader_url"),
                "subscribers": info.get("channel_follower_count"),
                "description": info.get("description"),
                "thumbnail": _best_thumbnail(info),
            },
            "tab": tab,
            "summary": _summary(rows),
            "items": rows,
        }

    return _cached(f"channel:{target}:{limit}", run)


def get_playlist(url: str, limit: int = 50) -> Dict[str, Any]:
    url = (url or "").strip()
    if "list=" not in url:
        raise ScrapeError("Playlist URLs contain 'list='.", status=400)
    limit = _clamp(limit)

    def run():
        info = _extract(url, extract_flat="in_playlist", playlistend=limit)
        rows = normalize_listing(info, limit)
        return {
            "platform": "youtube",
            "playlist": {
                "id": info.get("id"),
                "title": info.get("title"),
                "channel": info.get("channel") or info.get("uploader"),
                "item_count": info.get("playlist_count"),
            },
            "summary": _summary(rows),
            "items": rows,
        }

    return _cached(f"playlist:{url}:{limit}", run)


def search(query: str, limit: int = 20) -> Dict[str, Any]:
    query = (query or "").strip()
    if not query:
        raise ScrapeError("A search query is required.", status=400)
    limit = _clamp(limit)

    def run():
        info = _extract(f"ytsearch{limit}:{query}", extract_flat="in_playlist")
        rows = normalize_listing(info, limit)
        return {"platform": "youtube", "query": query, "summary": _summary(rows), "items": rows}

    return _cached(f"search:{query}:{limit}", run)


def get_comments(url: str, limit: int = 100, sort: str = "top") -> Dict[str, Any]:
    target = video_url(url)
    limit = _clamp(limit)
    if sort not in COMMENT_SORTS:
        raise ScrapeError(f"sort must be one of {', '.join(COMMENT_SORTS)}.", status=400)

    def run():
        info = _extract(
            target,
            getcomments=True,
            extractor_args={
                "youtube": {
                    # max-comments, max-parents, max-replies, max-replies-per-thread
                    "max_comments": [str(limit), str(limit), "0", "0"],
                    "comment_sort": [sort],
                    "skip": ["dash", "hls"],
                }
            },
        )
        comments = [normalize_comment(c) for c in (info.get("comments") or [])][:limit]
        return {
            "platform": "youtube",
            "video": {
                "id": info.get("id"),
                "title": info.get("title"),
                "total_comments": info.get("comment_count"),
            },
            "sort": sort,
            "count": len(comments),
            "items": comments,
        }

    return _cached(f"comments:{target}:{limit}:{sort}", run)


# --------------------------------------------------------------------------- #
# CSV export
# --------------------------------------------------------------------------- #
def _flatten(row: Dict[str, Any], prefix: str = "") -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in row.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, f"{key}."))
        elif isinstance(v, list):
            if all(not isinstance(x, (dict, list)) for x in v):
                out[key] = ", ".join(str(x) for x in v)
            else:
                out[key] = json.dumps(v, ensure_ascii=False)
        else:
            out[key] = v
    return out


def to_csv(result: Dict[str, Any]) -> str:
    """CSV of the result's `items`, or of the single object for a video."""
    rows = result.get("items")
    if rows is None:
        rows = [result]
    flat = [_flatten(r) for r in rows]
    fields: List[str] = []
    for r in flat:
        for k in r:
            if k not in fields:
                fields.append(k)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(flat)
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
def _cli(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="python -m backend.scrapers.youtube", description="Free YouTube scraper (yt-dlp).")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("video", help="Metadata of one video")
    s.add_argument("url")

    s = sub.add_parser("channel", help="Videos of a channel")
    s.add_argument("url", help="Channel URL, @handle or UC… ID")
    s.add_argument("--tab", choices=CHANNEL_TABS, default="videos")
    s.add_argument("--limit", type=int, default=30)

    s = sub.add_parser("playlist", help="Items of a playlist")
    s.add_argument("url")
    s.add_argument("--limit", type=int, default=50)

    s = sub.add_parser("search", help="Search YouTube")
    s.add_argument("query")
    s.add_argument("--limit", type=int, default=20)

    s = sub.add_parser("comments", help="Comments of a video")
    s.add_argument("url")
    s.add_argument("--limit", type=int, default=100)
    s.add_argument("--sort", choices=COMMENT_SORTS, default="top")

    for name in ("video", "channel", "playlist", "search", "comments"):
        sp = sub.choices[name]
        sp.add_argument("--csv", metavar="FILE", help="Write CSV to FILE instead of printing JSON")
        sp.add_argument("--json", metavar="FILE", help="Write JSON to FILE instead of printing it")

    args = p.parse_args(argv)
    try:
        if args.cmd == "video":
            result = get_video(args.url)
        elif args.cmd == "channel":
            result = get_channel(args.url, args.tab, args.limit)
        elif args.cmd == "playlist":
            result = get_playlist(args.url, args.limit)
        elif args.cmd == "search":
            result = search(args.query, args.limit)
        else:
            result = get_comments(args.url, args.limit, args.sort)
    except ScrapeError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.csv:
        with open(args.csv, "w", encoding="utf-8-sig", newline="") as f:
            f.write(to_csv(result))
        print(f"Saved CSV to {args.csv}", file=sys.stderr)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"Saved JSON to {args.json}", file=sys.stderr)
    if not args.csv and not args.json:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(_cli())

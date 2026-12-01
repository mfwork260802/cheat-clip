"""One post shape for every platform, plus the campaign summary."""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional


class HashtagError(Exception):
    """Raised when a platform cannot be scraped. `status` is a suggested HTTP status."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def clean_tag(tag: str) -> str:
    tag = (tag or "").strip().lstrip("#").strip()
    tag = re.sub(r"\s+", "", tag)
    if not tag or not re.match(r"^[\w.]+$", tag, re.UNICODE):
        raise HashtagError("Give a hashtag such as #namakampanye (letters, numbers, _ only).", status=400)
    return tag.lower()


HASHTAG_RE = re.compile(r"#([\w.]+)", re.UNICODE)


def hashtags_in(text: Optional[str]) -> List[str]:
    seen: List[str] = []
    for t in HASHTAG_RE.findall(text or ""):
        t = t.rstrip(".").lower()
        if t and t not in seen:
            seen.append(t)
    return seen


def to_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def iso_from_ts(ts: Any) -> Optional[str]:
    ts = to_int(ts)
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def make_post(
    *,
    platform: str,
    id: Any,
    url: Optional[str],
    type: str,
    caption: Optional[str],
    published_at: Optional[str],
    username: Optional[str] = None,
    display_name: Optional[str] = None,
    author_id: Any = None,
    author_url: Optional[str] = None,
    followers: Any = None,
    verified: Optional[bool] = None,
    views: Any = None,
    likes: Any = None,
    comments: Any = None,
    shares: Any = None,
    saves: Any = None,
    duration_seconds: Any = None,
    thumbnail: Optional[str] = None,
    music: Optional[str] = None,
    hashtags: Optional[List[str]] = None,
) -> Dict[str, Any]:
    metrics = {
        "views": to_int(views),
        "likes": to_int(likes),
        "comments": to_int(comments),
        "shares": to_int(shares),
        "saves": to_int(saves),
    }
    return {
        "platform": platform,
        "id": str(id) if id is not None else None,
        "url": url,
        "type": type,
        "caption": caption,
        "hashtags": hashtags if hashtags is not None else hashtags_in(caption),
        "published_at": published_at,
        "author": {
            "username": username,
            "name": display_name,
            "id": str(author_id) if author_id is not None else None,
            "url": author_url,
            "followers": to_int(followers),
            "verified": verified,
        },
        "metrics": metrics,
        "engagement_rate_percent": engagement_rate(metrics),
        "duration_seconds": duration_seconds,
        "thumbnail": thumbnail,
        "music": music,
    }


def engagement_rate(m: Dict[str, Optional[int]]) -> Optional[float]:
    views = m.get("views")
    if not views:
        return None
    inter = sum(m.get(k) or 0 for k in ("likes", "comments", "shares", "saves"))
    return round(inter / views * 100, 2)


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def filter_posts(
    posts: Iterable[Dict[str, Any]],
    tag: str,
    since: Optional[str] = None,
    until: Optional[str] = None,
    strict: bool = False,
) -> List[Dict[str, Any]]:
    """Drops duplicates, posts outside [since, until] and, with strict, posts whose
    caption does not literally contain #tag (useful for unique campaign hashtags)."""
    since_dt, until_dt = _parse_iso(since), _parse_iso(until)
    if until_dt and until and len(until) == 10:  # a bare date includes the whole day
        until_dt = until_dt.replace(hour=23, minute=59, second=59)
    out, seen = [], set()
    for p in posts:
        key = (p["platform"], p["id"])
        if key in seen:
            continue
        seen.add(key)
        if strict and tag not in p.get("hashtags", []):
            continue
        pub = _parse_iso(p.get("published_at"))
        if since_dt and pub and pub < since_dt:
            continue
        if until_dt and pub and pub > until_dt:
            continue
        out.append(p)
    return out


def summarize(posts: List[Dict[str, Any]], top_n: int = 10) -> Dict[str, Any]:
    totals: Dict[str, int] = {k: 0 for k in ("views", "likes", "comments", "shares", "saves")}
    creators: Dict[str, Dict[str, Any]] = {}
    per_day: Dict[str, int] = defaultdict(int)
    per_platform: Dict[str, int] = defaultdict(int)

    for p in posts:
        per_platform[p["platform"]] += 1
        for k in totals:
            totals[k] += p["metrics"].get(k) or 0
        if p.get("published_at"):
            per_day[p["published_at"][:10]] += 1
        user = p["author"].get("username") or p["author"].get("id")
        if user:
            key = f'{p["platform"]}:{user}'
            c = creators.setdefault(key, {
                "platform": p["platform"],
                "username": user,
                "followers": p["author"].get("followers"),
                "posts": 0,
                "views": 0,
                "likes": 0,
            })
            c["posts"] += 1
            c["views"] += p["metrics"].get("views") or 0
            c["likes"] += p["metrics"].get("likes") or 0

    by_views = sorted(posts, key=lambda p: p["metrics"].get("views") or 0, reverse=True)
    return {
        "posts": len(posts),
        "creators": len(creators),
        "per_platform": dict(per_platform),
        "totals": totals,
        "engagement_rate_percent": engagement_rate(totals),
        "posts_per_day": dict(sorted(per_day.items())),
        "top_posts": [
            {"platform": p["platform"], "url": p["url"], "username": p["author"].get("username"),
             "views": p["metrics"].get("views"), "likes": p["metrics"].get("likes")}
            for p in by_views[:top_n]
        ],
        "top_creators": sorted(creators.values(), key=lambda c: c["views"], reverse=True)[:top_n],
    }

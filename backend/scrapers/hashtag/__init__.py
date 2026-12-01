"""Hashtag tracker: every post that uses a hashtag, across platforms, in one shape.

    from backend.scrapers.hashtag import track
    report = track("namakampanye", platforms=["tiktok", "instagram", "youtube"], limit=100)

The report holds `posts` (same fields on every platform), a `summary` (totals,
engagement, top posts, top creators, posts per day) and per-platform `errors`,
so one platform failing never loses the others' results.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.scrapers.hashtag.models import HashtagError, clean_tag, filter_posts, summarize

PLATFORMS = ("tiktok", "instagram", "youtube")
COMING_LATER = {
    "threads": "Threads is not supported yet.",
    "facebook": "Facebook is not supported yet.",
}
MAX_LIMIT = 1000


def _proxy() -> Optional[str]:
    try:
        from backend.utils.proxy import get_proxy_url
        return get_proxy_url()
    except Exception:
        return None


def scrape_platform(
    platform: str,
    tag: str,
    limit: int = 50,
    youtube_enrich: bool = True,
    instagram_tab: str = "recent",
    dump_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Raw scrape of one platform: {"posts": [...], plus platform info}."""
    tag = clean_tag(tag)
    limit = max(1, min(int(limit), MAX_LIMIT))
    if platform == "youtube":
        from backend.scrapers.hashtag import youtube
        return {"posts": youtube.scrape(tag, limit, enrich=youtube_enrich)}
    if platform == "tiktok":
        from backend.scrapers.hashtag import tiktok
        return tiktok.scrape(tag, limit, proxy=_proxy(), dump_dir=dump_dir)
    if platform == "instagram":
        from backend.scrapers.hashtag import instagram
        return instagram.scrape(tag, limit, tab=instagram_tab, proxy=_proxy(), dump_dir=dump_dir)
    if platform in COMING_LATER:
        raise HashtagError(COMING_LATER[platform], status=501)
    raise HashtagError(f"Unknown platform '{platform}'. Use: {', '.join(PLATFORMS)}.", status=400)


def track(
    tag: str,
    platforms: Optional[List[str]] = None,
    limit: int = 50,
    since: Optional[str] = None,
    until: Optional[str] = None,
    strict: bool = False,
    youtube_enrich: bool = True,
    instagram_tab: str = "recent",
    dump_dir: Optional[str] = None,
) -> Dict[str, Any]:
    tag = clean_tag(tag)
    platforms = [p.strip().lower() for p in (platforms or list(PLATFORMS)) if p.strip()]
    platforms = list(dict.fromkeys(platforms))

    def run(platform):
        try:
            return platform, scrape_platform(platform, tag, limit, youtube_enrich, instagram_tab, dump_dir), None
        except HashtagError as e:
            return platform, None, {"message": str(e), "status": e.status}
        except Exception as e:  # keep the other platforms' results
            return platform, None, {"message": f"Unexpected error: {e}", "status": 500}

    with ThreadPoolExecutor(max_workers=len(platforms) or 1) as pool:
        results = list(pool.map(run, platforms))

    posts: List[Dict[str, Any]] = []
    errors: Dict[str, Dict[str, Any]] = {}
    platform_info: Dict[str, Any] = {}
    for platform, result, err in results:
        if err:
            errors[platform] = err
            continue
        posts.extend(result["posts"])
        extra = {k: v for k, v in result.items() if k != "posts"}
        if extra:
            platform_info[platform] = extra

    posts = filter_posts(posts, tag, since=since, until=until, strict=strict)
    posts.sort(key=lambda p: p.get("published_at") or "", reverse=True)
    return {
        "hashtag": tag,
        "scraped_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "platforms": platforms,
        "filters": {"since": since, "until": until, "strict": strict, "limit_per_platform": limit},
        "summary": summarize(posts),
        "platform_info": platform_info,
        "errors": errors,
        "posts": posts,
    }


__all__ = ["track", "scrape_platform", "HashtagError", "PLATFORMS"]

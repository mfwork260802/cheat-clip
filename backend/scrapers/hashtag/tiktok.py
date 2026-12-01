"""TikTok hashtag page (tiktok.com/tag/<tag>) via a headless browser.

TikTok's web API needs request signatures that change often. Instead of
re-implementing them, we open the tag page in Chromium (Playwright), scroll it,
and read the JSON the page itself fetches from /api/challenge/item_list/.

Setup (once): pip install playwright && playwright install chromium

Environment:
  TIKTOK_COOKIES          optional "name=value; name2=value2" cookie string from a
                          logged-in browser; helps when TikTok asks to log in.
  TIKTOK_HEADLESS=0       show the browser window (useful when debugging).
  PLAYWRIGHT_CHROMIUM_PATH  use a specific Chromium binary.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from backend.scrapers.hashtag.models import HashtagError, iso_from_ts, make_post

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _stat(item: Dict[str, Any], key: str):
    # statsV2 holds exact counts as strings; stats may be rounded or missing.
    v2 = (item.get("statsV2") or {}).get(key)
    return v2 if v2 not in (None, "") else (item.get("stats") or {}).get(key)


def normalize_item(item: Dict[str, Any]) -> Dict[str, Any]:
    author = item.get("author") or {}
    username = author.get("uniqueId")
    vid = item.get("id")
    is_photo = bool(item.get("imagePost"))
    tags = [
        (t.get("hashtagName") or "").lower()
        for t in (item.get("textExtra") or [])
        if t.get("hashtagName")
    ] or None
    video = item.get("video") or {}
    music = item.get("music") or {}
    return make_post(
        platform="tiktok",
        id=vid,
        url=f"https://www.tiktok.com/@{username}/{'photo' if is_photo else 'video'}/{vid}" if username and vid else None,
        type="photo" if is_photo else "video",
        caption=item.get("desc"),
        published_at=iso_from_ts(item.get("createTime")),
        username=username,
        display_name=author.get("nickname"),
        author_id=author.get("id"),
        author_url=f"https://www.tiktok.com/@{username}" if username else None,
        followers=(item.get("authorStats") or {}).get("followerCount"),
        verified=author.get("verified"),
        views=_stat(item, "playCount"),
        likes=_stat(item, "diggCount"),
        comments=_stat(item, "commentCount"),
        shares=_stat(item, "shareCount"),
        saves=_stat(item, "collectCount"),
        duration_seconds=video.get("duration"),
        thumbnail=video.get("cover") or video.get("originCover"),
        music=" - ".join(x for x in (music.get("title"), music.get("authorName")) if x) or None,
        hashtags=tags,
    )


def _cookie_list(raw: str) -> List[Dict[str, Any]]:
    cookies = []
    for part in raw.split(";"):
        if "=" in part:
            name, value = part.strip().split("=", 1)
            if name:
                cookies.append({"name": name, "value": value, "domain": ".tiktok.com", "path": "/"})
    return cookies


def scrape(
    tag: str,
    limit: int = 50,
    timeout_seconds: int = 90,
    proxy: Optional[str] = None,
    dump_dir: Optional[str] = None,
    context_hook: Optional[Callable[[Any], None]] = None,
) -> Dict[str, Any]:
    """Returns {"challenge": {...}, "posts": [...]}.
    `context_hook(browser_context)` runs before the page opens (tests use it to fake TikTok)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise HashtagError(
            "TikTok needs Playwright: pip install playwright && playwright install chromium", status=501
        ) from e

    items: Dict[str, Dict[str, Any]] = {}
    challenge: Dict[str, Any] = {}
    dumps: List[Any] = []
    has_more = {"value": True}

    def on_response(resp):
        url = resp.url
        if "/api/challenge/item_list" not in url and "/api/challenge/detail" not in url:
            return
        try:
            data = resp.json()
        except Exception:
            return
        if dump_dir:
            dumps.append({"url": url, "data": data})
        if "/api/challenge/detail" in url:
            challenge.update(data.get("challengeInfo") or {})
            return
        for it in data.get("itemList") or []:
            if it.get("id"):
                items[it["id"]] = it
        if data.get("hasMore") is False:
            has_more["value"] = False

    launch: Dict[str, Any] = {"headless": os.environ.get("TIKTOK_HEADLESS", "1") != "0"}
    if os.environ.get("PLAYWRIGHT_CHROMIUM_PATH"):
        launch["executable_path"] = os.environ["PLAYWRIGHT_CHROMIUM_PATH"]
    if proxy:
        launch["proxy"] = {"server": proxy}

    page_html = ""
    with sync_playwright() as p:
        browser = p.chromium.launch(**launch)
        try:
            ctx = browser.new_context(user_agent=USER_AGENT, locale="en-US", viewport={"width": 1366, "height": 900})
            raw_cookies = os.environ.get("TIKTOK_COOKIES", "").strip()
            if raw_cookies:
                ctx.add_cookies(_cookie_list(raw_cookies))
            if context_hook:
                context_hook(ctx)
            page = ctx.new_page()
            page.on("response", on_response)
            try:
                page.goto(f"https://www.tiktok.com/tag/{tag}", wait_until="domcontentloaded", timeout=45000)
            except Exception as e:
                raise HashtagError(f"Could not open TikTok: {e}") from e

            deadline = time.monotonic() + timeout_seconds
            last_count, idle_rounds = -1, 0
            while time.monotonic() < deadline and len(items) < limit and has_more["value"]:
                page.mouse.wheel(0, 4000)
                page.wait_for_timeout(1500)
                if len(items) == last_count:
                    idle_rounds += 1
                    if idle_rounds >= 6:
                        break
                else:
                    idle_rounds = 0
                last_count = len(items)
            page_html = page.content() if not items else ""
        finally:
            browser.close()

    if dump_dir:
        Path(dump_dir).mkdir(parents=True, exist_ok=True)
        Path(dump_dir, f"tiktok-{tag}.json").write_text(json.dumps(dumps, ensure_ascii=False, indent=1), encoding="utf-8")

    if not items:
        hint = ""
        low = page_html.lower()
        if "captcha" in low or "verify" in low:
            hint = " TikTok showed a captcha: try TIKTOK_COOKIES, a residential proxy, or TIKTOK_HEADLESS=0."
        elif "couldn't find this hashtag" in low or "couldn't find" in low:
            raise HashtagError(f"TikTok has no posts for #{tag}.", status=404)
        raise HashtagError(f"TikTok returned no posts for #{tag}.{hint}")

    posts = [normalize_item(it) for it in list(items.values())[:limit]]
    stats = challenge.get("statsV2") or challenge.get("stats") or {}
    return {
        "challenge": {
            "id": (challenge.get("challenge") or {}).get("id"),
            "title": (challenge.get("challenge") or {}).get("title") or tag,
            "video_count": stats.get("videoCount"),
            "view_count": stats.get("viewCount"),
        },
        "posts": posts,
    }

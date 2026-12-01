"""Instagram hashtag posts via Instagram's own web API.

Instagram only shows hashtag results to logged-in users, so this needs the
cookies of an Instagram account. Use a secondary account, not your main one:
heavy scraping can get an account rate-limited or checkpointed.

Environment (either one):
  INSTAGRAM_COOKIES     full cookie string copied from a logged-in browser
                        ("sessionid=...; csrftoken=...; ds_user_id=...")
  INSTAGRAM_SESSIONID   just the sessionid cookie value

Two strategies are tried in order, since Instagram moves hashtag pages around:
  1. /api/v1/tags/web_info/ + /api/v1/tags/<tag>/sections/   (hashtag page)
  2. /api/v1/fbsearch/web/top_serp/?query=%23<tag>           (keyword search grid)
"""
from __future__ import annotations

import json
import os
import random
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import requests

from backend.scrapers.hashtag.models import HashtagError, iso_from_ts, make_post

APP_ID = "936619743392459"
BASE = "https://www.instagram.com"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MEDIA_TYPES = {1: "image", 2: "video", 8: "carousel"}


def _cookies() -> Dict[str, str]:
    raw = os.environ.get("INSTAGRAM_COOKIES", "").strip()
    jar: Dict[str, str] = {}
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            jar[k] = v
    sid = os.environ.get("INSTAGRAM_SESSIONID", "").strip()
    if sid:
        jar["sessionid"] = sid
    return jar


def _session(proxy: Optional[str]) -> requests.Session:
    cookies = _cookies()
    if not cookies.get("sessionid"):
        raise HashtagError(
            "Instagram needs a logged-in cookie. Set INSTAGRAM_SESSIONID (or INSTAGRAM_COOKIES) "
            "from a secondary Instagram account.",
            status=401,
        )
    s = requests.Session()
    s.headers.update({
        "User-Agent": USER_AGENT,
        "X-IG-App-ID": APP_ID,
        "X-Requested-With": "XMLHttpRequest",
        "X-ASBD-ID": "129477",
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Origin": BASE,
        "Referer": f"{BASE}/",
    })
    for k, v in cookies.items():
        s.cookies.set(k, v, domain=".instagram.com")
    if cookies.get("csrftoken"):
        s.headers["X-CSRFToken"] = cookies["csrftoken"]
    if proxy:
        s.proxies = {"http": proxy, "https": proxy}
    return s


def _json(resp: requests.Response) -> Dict[str, Any]:
    if resp.status_code in (401, 403):
        raise HashtagError("Instagram refused the cookie (logged out or checkpoint). Log in again and copy a fresh sessionid.", 401)
    if resp.status_code == 429:
        raise HashtagError("Instagram rate limit hit. Wait a while before trying again.", 429)
    if resp.status_code == 404:
        raise HashtagError("Not found on Instagram.", 404)
    try:
        data = resp.json()
    except ValueError:
        text = resp.text[:200].lower()
        if "login" in text:
            raise HashtagError("Instagram sent the login page: the cookie is no longer valid.", 401)
        raise HashtagError(f"Instagram returned a non-JSON response (HTTP {resp.status_code}).")
    if isinstance(data, dict) and data.get("status") == "fail":
        msg = data.get("message") or "request failed"
        if "login" in str(msg).lower() or data.get("require_login"):
            raise HashtagError("Instagram asks to log in again: refresh the sessionid cookie.", 401)
        raise HashtagError(f"Instagram: {msg}")
    return data


def iter_media(node: Any) -> Iterator[Dict[str, Any]]:
    """Finds every media object in a response, wherever Instagram nests it."""
    if isinstance(node, dict):
        if node.get("code") and node.get("pk") and ("taken_at" in node or "media_type" in node):
            yield node  # carousel children belong to this post, so do not descend
            return
        for v in node.values():
            yield from iter_media(v)
    elif isinstance(node, list):
        for v in node:
            yield from iter_media(v)


def normalize_media(m: Dict[str, Any]) -> Dict[str, Any]:
    user = m.get("user") or m.get("owner") or {}
    username = user.get("username")
    caption = (m.get("caption") or {}).get("text") if isinstance(m.get("caption"), dict) else m.get("caption")
    is_reel = m.get("product_type") == "clips"
    kind = "reel" if is_reel else MEDIA_TYPES.get(m.get("media_type"), "post")
    code = m.get("code")
    thumb = None
    cands = ((m.get("image_versions2") or {}).get("candidates")) or []
    if cands:
        thumb = cands[0].get("url")
    hidden = m.get("like_and_view_counts_disabled")
    return make_post(
        platform="instagram",
        id=m.get("pk") or m.get("id"),
        url=f"{BASE}/{'reel' if is_reel else 'p'}/{code}/" if code else None,
        type=kind,
        caption=caption,
        published_at=iso_from_ts(m.get("taken_at")),
        username=username,
        display_name=user.get("full_name"),
        author_id=user.get("pk") or user.get("id"),
        author_url=f"{BASE}/{username}/" if username else None,
        followers=user.get("follower_count"),
        verified=user.get("is_verified"),
        views=m.get("play_count") or m.get("ig_play_count") or m.get("view_count") or m.get("video_view_count"),
        likes=None if hidden else m.get("like_count"),
        comments=m.get("comment_count"),
        shares=m.get("reshare_count") or m.get("share_count"),
        duration_seconds=m.get("video_duration"),
        thumbnail=thumb,
        music=_music_title(m),
    )


def _music_title(m: Dict[str, Any]) -> Optional[str]:
    clips = m.get("clips_metadata") or {}
    music = (clips.get("music_info") or {}).get("music_asset_info") or {}
    original = clips.get("original_sound_info") or {}
    return music.get("title") or original.get("original_audio_title")


def _pause():
    time.sleep(random.uniform(1.5, 3.5))


def _strategy_tag_page(s, tag, limit, tab, dumps) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    data = _json(s.get(f"{BASE}/api/v1/tags/web_info/", params={"tag_name": tag}, timeout=20))
    dumps.append({"step": "web_info", "data": data})
    root = data.get("data") or data
    info = {"name": root.get("name") or tag, "media_count": root.get("media_count")}
    media = {m["pk"]: m for m in iter_media(root.get(tab) or root)}

    section = root.get(tab) or {}
    more = section.get("more_available")
    max_id, page = section.get("next_max_id"), section.get("next_page")
    while more and max_id and len(media) < limit:
        _pause()
        resp = s.post(
            f"{BASE}/api/v1/tags/{tag}/sections/",
            data={"include_persistent": 0, "max_id": max_id, "page": page or 1, "surface": "grid", "tab": tab},
            timeout=20,
        )
        d = _json(resp)
        dumps.append({"step": "sections", "data": d})
        before = len(media)
        for m in iter_media(d.get("sections") or []):
            media.setdefault(m["pk"], m)
        if len(media) == before:
            break
        more, max_id, page = d.get("more_available"), d.get("next_max_id"), d.get("next_page")
    return list(media.values()), info


def _strategy_search(s, tag, limit, dumps) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    params: Dict[str, Any] = {"enable_metadata": "true", "query": f"#{tag}"}
    media: Dict[Any, Dict[str, Any]] = {}
    for _ in range(20):
        d = _json(s.get(f"{BASE}/api/v1/fbsearch/web/top_serp/", params=params, timeout=20))
        dumps.append({"step": "top_serp", "data": d})
        before = len(media)
        for m in iter_media(d.get("media_grid") or d):
            media.setdefault(m["pk"], m)
        grid = d.get("media_grid") or {}
        next_max = grid.get("next_max_id") or d.get("next_max_id")
        more = grid.get("has_more", d.get("has_more", bool(next_max)))
        if len(media) >= limit or len(media) == before or not more or not next_max:
            break
        params["next_max_id"] = next_max
        if grid.get("rank_token"):
            params["rank_token"] = grid["rank_token"]
        _pause()
    return list(media.values()), {"name": tag, "media_count": None}


def scrape(
    tag: str,
    limit: int = 50,
    tab: str = "recent",
    proxy: Optional[str] = None,
    dump_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """`tab`: 'recent' (newest first, when Instagram still offers it) or 'top'."""
    s = _session(proxy)
    dumps: List[Any] = []
    errors = []
    media: List[Dict[str, Any]] = []
    info: Dict[str, Any] = {"name": tag, "media_count": None}
    try:
        for strategy in (lambda: _strategy_tag_page(s, tag, limit, tab, dumps),
                         lambda: _strategy_search(s, tag, limit, dumps)):
            try:
                media, info = strategy()
            except HashtagError as e:
                if e.status in (401, 429):
                    raise
                errors.append(str(e))
                continue
            if media:
                break
    finally:
        if dump_dir:
            Path(dump_dir).mkdir(parents=True, exist_ok=True)
            Path(dump_dir, f"instagram-{tag}.json").write_text(json.dumps(dumps, ensure_ascii=False, indent=1), encoding="utf-8")

    if not media:
        detail = f" ({'; '.join(errors)})" if errors else ""
        raise HashtagError(f"Instagram returned no posts for #{tag}{detail}.", status=404 if not errors else 502)
    return {"hashtag": info, "posts": [normalize_media(m) for m in media[:limit]]}

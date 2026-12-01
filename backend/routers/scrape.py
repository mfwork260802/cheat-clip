"""HTTP endpoints for the scrapers. Add `format=csv` to download a spreadsheet."""
from typing import Any, Callable, Dict, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from backend.scrapers import hashtag as ht
from backend.scrapers import youtube as yt

router = APIRouter(prefix="/api/scrape", tags=["Scraper"])

Fmt = Literal["json", "csv"]


async def _run(fn: Callable[..., Dict[str, Any]], fmt: str, filename: str, *args: Any):
    try:
        result = await run_in_threadpool(fn, *args)
    except yt.ScrapeError as e:
        raise HTTPException(status_code=e.status, detail=str(e))
    if fmt == "csv":
        return Response(
            content="﻿" + yt.to_csv(result),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'},
        )
    return result


@router.get("/youtube/video", summary="Metadata of one YouTube video, short or live")
async def youtube_video(
    url: str = Query(..., description="Video URL or 11-character video ID"),
    format: Fmt = "json",
):
    return await _run(yt.get_video, format, "youtube-video", url)


@router.get("/youtube/channel", summary="Latest videos, shorts or streams of a channel")
async def youtube_channel(
    url: str = Query(..., description="Channel URL, @handle or UC… channel ID"),
    tab: Literal["videos", "shorts", "streams"] = "videos",
    limit: int = Query(30, ge=1, le=yt.MAX_LIMIT),
    format: Fmt = "json",
):
    return await _run(yt.get_channel, format, f"youtube-channel-{tab}", url, tab, limit)


@router.get("/youtube/playlist", summary="Items of a playlist")
async def youtube_playlist(
    url: str = Query(..., description="Playlist URL (contains list=)"),
    limit: int = Query(50, ge=1, le=yt.MAX_LIMIT),
    format: Fmt = "json",
):
    return await _run(yt.get_playlist, format, "youtube-playlist", url, limit)


@router.get("/youtube/search", summary="Search YouTube")
async def youtube_search(
    q: str = Query(..., min_length=1, description="Search keywords"),
    limit: int = Query(20, ge=1, le=yt.MAX_LIMIT),
    format: Fmt = "json",
):
    return await _run(yt.search, format, "youtube-search", q, limit)


@router.get("/youtube/comments", summary="Top-level comments of a video")
async def youtube_comments(
    url: str = Query(..., description="Video URL or ID"),
    limit: int = Query(100, ge=1, le=yt.MAX_LIMIT),
    sort: Literal["top", "new"] = "top",
    format: Fmt = "json",
):
    return await _run(yt.get_comments, format, "youtube-comments", url, limit, sort)


# --------------------------------------------------------------------------- #
# Hashtag tracker
# --------------------------------------------------------------------------- #
def _hashtag_response(report: Dict[str, Any], fmt: str, filename: str):
    if fmt == "csv":
        return Response(
            content="﻿" + yt.to_csv({"items": report["posts"]}),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}.csv"'},
        )
    return report


@router.get("/hashtag", summary="Track a hashtag on TikTok, Instagram and YouTube in one report")
async def hashtag_track(
    tag: str = Query(..., description="Hashtag, with or without #"),
    platforms: str = Query("tiktok,instagram,youtube", description="Comma list"),
    limit: int = Query(50, ge=1, le=ht.MAX_LIMIT, description="Max posts per platform"),
    since: Optional[str] = Query(None, description="Only posts on/after this date (YYYY-MM-DD)"),
    until: Optional[str] = Query(None, description="Only posts on/before this date (YYYY-MM-DD)"),
    strict: bool = Query(False, description="Keep only captions containing the exact #tag"),
    youtube_enrich: bool = Query(True, description="Open each YouTube video for likes, comments and date"),
    instagram_tab: Literal["recent", "top"] = "recent",
    format: Fmt = "json",
):
    try:
        report = await run_in_threadpool(
            ht.track, tag, platforms.split(","), limit, since, until, strict, youtube_enrich, instagram_tab
        )
    except ht.HashtagError as e:
        raise HTTPException(status_code=e.status, detail=str(e))
    return _hashtag_response(report, format, f"hashtag-{report['hashtag']}")


@router.get("/hashtag/{platform}", summary="Track a hashtag on one platform")
async def hashtag_one_platform(
    platform: Literal["tiktok", "instagram", "youtube", "threads", "facebook"],
    tag: str = Query(..., description="Hashtag, with or without #"),
    limit: int = Query(50, ge=1, le=ht.MAX_LIMIT),
    since: Optional[str] = None,
    until: Optional[str] = None,
    strict: bool = False,
    youtube_enrich: bool = True,
    instagram_tab: Literal["recent", "top"] = "recent",
    format: Fmt = "json",
):
    try:
        report = await run_in_threadpool(
            ht.track, tag, [platform], limit, since, until, strict, youtube_enrich, instagram_tab
        )
    except ht.HashtagError as e:
        raise HTTPException(status_code=e.status, detail=str(e))
    if report["errors"] and not report["posts"]:
        err = report["errors"][platform]
        raise HTTPException(status_code=err["status"], detail=err["message"])
    return _hashtag_response(report, format, f"hashtag-{platform}-{report['hashtag']}")

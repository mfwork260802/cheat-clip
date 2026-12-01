"""Offline tests for backend.scrapers.youtube: yt-dlp is replaced by fixtures.

Run: python -m pytest backend/tests -q
"""
import pytest

from backend.scrapers import youtube as yt

VIDEO_INFO = {
    "id": "dQw4w9WgXcQ",
    "webpage_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "title": "Sample video",
    "description": "desc",
    "upload_date": "20240115",
    "duration": 212,
    "view_count": 1000,
    "like_count": 90,
    "comment_count": 10,
    "tags": ["a", "b"],
    "categories": ["Music"],
    "channel": "Sample Channel",
    "channel_id": "UC" + "x" * 22,
    "channel_url": "https://www.youtube.com/channel/UC" + "x" * 22,
    "uploader_id": "@sample",
    "channel_follower_count": 5000,
    "thumbnails": [
        {"url": "small.jpg", "width": 120, "height": 90},
        {"url": "big.jpg", "width": 1280, "height": 720},
    ],
    "chapters": [{"title": "Intro", "start_time": 0, "end_time": 10}],
    "heatmap": [{"start_time": 0, "end_time": 1, "value": 1}],
    "live_status": "not_live",
}

CHANNEL_INFO = {
    "id": "UC" + "x" * 22,
    "channel": "Sample Channel",
    "uploader_id": "@sample",
    "channel_follower_count": 5000,
    "entries": [
        {"id": "aaaaaaaaaaa", "url": "https://www.youtube.com/watch?v=aaaaaaaaaaa", "title": "One", "view_count": 100, "duration": 60},
        {"id": "bbbbbbbbbbb", "url": "https://www.youtube.com/shorts/bbbbbbbbbbb", "title": "Two", "view_count": 300},
        None,
        {"id": "ccccccccccc", "title": "Three", "view_count": None},
    ],
}


@pytest.fixture(autouse=True)
def fake_ytdlp(monkeypatch):
    calls = []

    def fake_extract(url, **opts):
        calls.append((url, opts))
        if "search" in url:
            return {"entries": CHANNEL_INFO["entries"]}
        if "/videos" in url or "/shorts" in url or "/streams" in url or "list=" in url:
            return CHANNEL_INFO
        if opts.get("getcomments"):
            return {
                **VIDEO_INFO,
                "comments": [
                    {"id": "c1", "author": "@a", "text": "nice", "like_count": 5, "timestamp": 1700000000, "parent": "root", "is_pinned": True},
                    {"id": "c2", "author": "@b", "text": "ok", "like_count": 1, "parent": "root", "author_is_uploader": True},
                ],
            }
        return VIDEO_INFO

    yt.clear_cache()
    monkeypatch.setattr(yt, "_extract", fake_extract)
    return calls


def test_video_normalised():
    v = yt.get_video("dQw4w9WgXcQ")
    assert v["title"] == "Sample video"
    assert v["published_at"] == "2024-01-15"
    assert v["engagement_rate_percent"] == 10.0
    assert v["thumbnail"] == "big.jpg"
    assert v["channel"]["subscribers"] == 5000
    assert v["chapters"][0]["title"] == "Intro"
    assert v["has_heatmap"] is True


def test_video_is_cached(fake_ytdlp):
    yt.get_video("dQw4w9WgXcQ")
    yt.get_video("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert len(fake_ytdlp) == 1


@pytest.mark.parametrize(
    "value,expected",
    [
        ("@sample", "https://www.youtube.com/@sample/videos"),
        ("UC" + "x" * 22, "https://www.youtube.com/channel/UC" + "x" * 22 + "/videos"),
        ("https://www.youtube.com/@sample/shorts", "https://www.youtube.com/@sample/videos"),
        ("youtube.com/@sample/", "https://youtube.com/@sample/videos"),
    ],
)
def test_channel_url(value, expected):
    assert yt.channel_url(value) == expected


def test_bad_inputs():
    with pytest.raises(yt.ScrapeError):
        yt.video_url("https://example.com/x")
    with pytest.raises(yt.ScrapeError):
        yt.channel_url("sample")
    with pytest.raises(yt.ScrapeError):
        yt.channel_url("@sample", tab="about")
    with pytest.raises(yt.ScrapeError):
        yt.get_playlist("https://www.youtube.com/watch?v=x")


def test_channel_listing_and_summary():
    c = yt.get_channel("@sample", limit=10)
    assert c["channel"]["name"] == "Sample Channel"
    assert [r["id"] for r in c["items"]] == ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"]
    assert c["items"][1]["type"] == "short"
    assert c["items"][2]["url"] == "https://www.youtube.com/watch?v=ccccccccccc"
    assert c["summary"] == {"count": 3, "total_views": 400, "average_views": 200, "max_views": 300}


def test_limit_applies():
    assert len(yt.get_channel("@sample", limit=1)["items"]) == 1
    assert len(yt.search("x", limit=2)["items"]) == 2


def test_comments():
    c = yt.get_comments("dQw4w9WgXcQ", limit=1)
    assert c["count"] == 1
    first = c["items"][0]
    assert first["is_pinned"] is True and first["parent"] is None
    assert first["published_at"].startswith("2023-11-14")


def test_csv_export():
    text = yt.to_csv(yt.get_channel("@sample"))
    header = text.splitlines()[0]
    assert header.startswith("id,url,type,title,views")
    assert len(text.strip().splitlines()) == 4
    single = yt.to_csv(yt.get_video("dQw4w9WgXcQ"))
    assert "channel.name" in single.splitlines()[0]


def test_http_endpoints():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.routers.scrape import router

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    r = client.get("/api/scrape/youtube/video", params={"url": "dQw4w9WgXcQ"})
    assert r.status_code == 200 and r.json()["views"] == 1000

    r = client.get("/api/scrape/youtube/channel", params={"url": "@sample", "format": "csv"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")

    r = client.get("/api/scrape/youtube/video", params={"url": "not a url"})
    assert r.status_code == 400

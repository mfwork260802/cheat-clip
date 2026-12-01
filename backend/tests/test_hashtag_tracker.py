"""Offline tests for the hashtag tracker. No real TikTok / Instagram / YouTube calls.

The TikTok test drives a real Chromium against a fake tiktok.com page, so it is
skipped when Playwright or a browser is not installed.
"""
import json
import os
from pathlib import Path

import pytest

from backend.scrapers import hashtag as ht
from backend.scrapers import youtube as yt
from backend.scrapers.hashtag import instagram, models, tiktok
from backend.scrapers.hashtag import youtube as ht_youtube

# --------------------------------------------------------------------------- #
# Fixtures shaped like the real platform responses
# --------------------------------------------------------------------------- #
def tiktok_item(i, ts=1764547200, tag="kampanyeku"):
    return {
        "id": f"75{i:017d}",
        "desc": f"video {i} #{tag} #fyp",
        "createTime": ts + i,
        "author": {"uniqueId": f"user{i % 3}", "nickname": f"User {i % 3}", "id": str(900 + i % 3), "verified": i == 0},
        "authorStats": {"followerCount": 1000 * (i % 3 + 1)},
        "stats": {"playCount": 1000, "diggCount": 100, "commentCount": 10, "shareCount": 5, "collectCount": 5},
        "statsV2": {"playCount": str(1000 + i), "diggCount": "100", "commentCount": "10", "shareCount": "5", "collectCount": "5"},
        "video": {"duration": 15, "cover": "cover.jpg"},
        "music": {"title": "original sound", "authorName": f"user{i % 3}"},
        "textExtra": [{"hashtagName": tag}, {"hashtagName": "fyp"}],
    }


def ig_media(pk, code, tag="kampanyeku", reel=True, ts=1764547200):
    return {
        "pk": str(pk),
        "id": f"{pk}_1",
        "code": code,
        "taken_at": ts,
        "media_type": 2 if reel else 1,
        "product_type": "clips" if reel else "feed",
        "caption": {"text": f"post #{tag}"},
        "like_count": 50,
        "comment_count": 5,
        "play_count": 500 if reel else None,
        "user": {"username": "iguser", "full_name": "IG User", "pk": "77", "is_verified": False},
        "image_versions2": {"candidates": [{"url": "thumb.jpg"}]},
        "clips_metadata": {"original_sound_info": {"original_audio_title": "Original audio"}},
    }


# --------------------------------------------------------------------------- #
# models
# --------------------------------------------------------------------------- #
def test_clean_tag():
    assert models.clean_tag(" #KampanyeKu ") == "kampanyeku"
    with pytest.raises(models.HashtagError):
        models.clean_tag("#")
    with pytest.raises(models.HashtagError):
        models.clean_tag("bad-tag!")


def test_hashtags_in_caption():
    assert models.hashtags_in("Hi #Promo #promo #new_drop. end") == ["promo", "new_drop"]


def test_filter_and_summary():
    posts = [tiktok.normalize_item(tiktok_item(i)) for i in range(3)]
    posts.append(tiktok.normalize_item(tiktok_item(0)))  # duplicate
    other = tiktok.normalize_item(tiktok_item(9, tag="other"))
    old = tiktok.normalize_item(tiktok_item(5, ts=1600000000))

    kept = models.filter_posts(posts + [other, old], "kampanyeku", since="2025-01-01", strict=True)
    assert len(kept) == 3

    s = models.summarize(kept)
    assert s["posts"] == 3 and s["creators"] == 3
    assert s["totals"]["views"] == 1000 + 1001 + 1002
    assert s["engagement_rate_percent"] == round(3 * 120 / 3003 * 100, 2)
    assert s["top_posts"][0]["views"] == 1002
    assert sum(s["posts_per_day"].values()) == 3


def test_until_includes_whole_day():
    p = tiktok.normalize_item(tiktok_item(0, ts=1764590000))  # 2025-12-01 11:53 UTC
    assert models.filter_posts([p], "kampanyeku", until="2025-12-01") == [p]


# --------------------------------------------------------------------------- #
# TikTok
# --------------------------------------------------------------------------- #
def test_tiktok_normalize():
    p = tiktok.normalize_item(tiktok_item(1))
    assert p["url"] == "https://www.tiktok.com/@user1/video/75" + "0" * 16 + "1"
    assert p["metrics"] == {"views": 1001, "likes": 100, "comments": 10, "shares": 5, "saves": 5}
    assert p["hashtags"] == ["kampanyeku", "fyp"]
    assert p["author"]["followers"] == 2000
    assert p["published_at"].startswith("2025-12-01")


def _chromium_path():
    root = Path("/opt/pw-browsers")
    for c in sorted(root.glob("chromium-*/chrome-linux*/chrome")):
        return str(c)
    return None


@pytest.mark.skipif(
    not _chromium_path() and not os.environ.get("PLAYWRIGHT_CHROMIUM_PATH"),
    reason="no Chromium for Playwright",
)
def test_tiktok_scrape_with_fake_site(monkeypatch):
    pytest.importorskip("playwright")
    if not os.environ.get("PLAYWRIGHT_CHROMIUM_PATH"):
        monkeypatch.setenv("PLAYWRIGHT_CHROMIUM_PATH", _chromium_path())

    pages = [[tiktok_item(i) for i in range(0, 5)], [tiktok_item(i) for i in range(5, 10)], [tiktok_item(i) for i in range(10, 12)]]
    calls = {"n": 0}
    # The fake tag page asks for the next item_list page each time it is scrolled to the bottom.
    html = """<html><body style="margin:0"><div id="feed" style="height:3000px"></div><script>
      let cursor = 0, loading = false;
      fetch('/api/challenge/detail/?challengeName=kampanyeku');
      async function more(){ if(loading) return; loading = true;
        const r = await fetch('/api/challenge/item_list/?cursor=' + cursor); const d = await r.json();
        cursor += 1; document.getElementById('feed').style.height = (3000 + cursor*3000) + 'px'; loading = false; }
      more();
      window.addEventListener('scroll', () => { if (innerHeight + scrollY >= document.body.scrollHeight - 50) more(); });
    </script></body></html>"""

    def hook(ctx):
        def handle(route):
            url = route.request.url
            if "/api/challenge/item_list" in url:
                i = min(calls["n"], len(pages) - 1)
                calls["n"] += 1
                body = {"itemList": pages[i], "hasMore": i < len(pages) - 1}
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
            if "/api/challenge/detail" in url:
                body = {"challengeInfo": {"challenge": {"id": "123", "title": "kampanyeku"},
                                          "statsV2": {"videoCount": "12", "viewCount": "99999"}}}
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
            if url.startswith("https://www.tiktok.com/tag/"):
                return route.fulfill(status=200, content_type="text/html", body=html)
            return route.abort()

        ctx.route("**/*", handle)

    result = tiktok.scrape("kampanyeku", limit=8, timeout_seconds=40, context_hook=hook)
    assert len(result["posts"]) == 8
    assert result["challenge"] == {"id": "123", "title": "kampanyeku", "video_count": "12", "view_count": "99999"}
    assert calls["n"] >= 2  # it scrolled to load a second page


# --------------------------------------------------------------------------- #
# Instagram
# --------------------------------------------------------------------------- #
class FakeResp:
    def __init__(self, data, status=200):
        self._data, self.status_code, self.text = data, status, json.dumps(data)

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get(self, url, params=None, timeout=None):
        self.calls.append(("GET", url, params))
        return self.routes[("GET", url.split("instagram.com")[1])](params)

    def post(self, url, data=None, timeout=None):
        self.calls.append(("POST", url, data))
        return self.routes[("POST", url.split("instagram.com")[1])](data)


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(instagram, "_pause", lambda: None)


def test_instagram_requires_cookie(monkeypatch):
    monkeypatch.delenv("INSTAGRAM_SESSIONID", raising=False)
    monkeypatch.delenv("INSTAGRAM_COOKIES", raising=False)
    with pytest.raises(models.HashtagError) as e:
        instagram.scrape("kampanyeku")
    assert e.value.status == 401


def test_instagram_cookie_parsing(monkeypatch):
    monkeypatch.setenv("INSTAGRAM_COOKIES", "sessionid=abc; csrftoken=tok; ds_user_id=1")
    s = instagram._session(None)
    assert s.cookies.get("sessionid") == "abc"
    assert s.headers["X-CSRFToken"] == "tok"


def test_instagram_tag_page_with_pagination(monkeypatch, no_sleep):
    first = {"data": {"name": "kampanyeku", "media_count": 321, "recent": {
        "sections": [{"layout_content": {"medias": [{"media": ig_media(1, "AAA")}, {"media": ig_media(2, "BBB", reel=False)}]}}],
        "more_available": True, "next_max_id": "m1", "next_page": 2}}}
    second = {"sections": [{"layout_content": {"one_by_two_item": {"clips": {"items": [{"media": ig_media(3, "CCC")}]}}}}],
              "more_available": False}
    fake = FakeSession({
        ("GET", "/api/v1/tags/web_info/"): lambda p: FakeResp(first),
        ("POST", "/api/v1/tags/kampanyeku/sections/"): lambda d: FakeResp(second),
    })
    monkeypatch.setattr(instagram, "_session", lambda proxy: fake)

    out = instagram.scrape("kampanyeku", limit=10)
    assert out["hashtag"] == {"name": "kampanyeku", "media_count": 321}
    assert [p["url"] for p in out["posts"]] == [
        "https://www.instagram.com/reel/AAA/", "https://www.instagram.com/p/BBB/", "https://www.instagram.com/reel/CCC/"]
    reel = out["posts"][0]
    assert reel["metrics"]["views"] == 500 and reel["metrics"]["likes"] == 50
    assert reel["music"] == "Original audio"
    assert fake.calls[1][2]["max_id"] == "m1"


def test_instagram_falls_back_to_search(monkeypatch, no_sleep):
    serp = {"media_grid": {"sections": [{"layout_content": {"medias": [{"media": ig_media(9, "ZZZ")}]}}], "has_more": False}}
    fake = FakeSession({
        ("GET", "/api/v1/tags/web_info/"): lambda p: FakeResp({"status": "fail", "message": "Page not available"}),
        ("GET", "/api/v1/fbsearch/web/top_serp/"): lambda p: FakeResp(serp),
    })
    monkeypatch.setattr(instagram, "_session", lambda proxy: fake)
    out = instagram.scrape("kampanyeku")
    assert [p["id"] for p in out["posts"]] == ["9"]


def test_instagram_expired_cookie(monkeypatch, no_sleep):
    fake = FakeSession({("GET", "/api/v1/tags/web_info/"): lambda p: FakeResp({}, status=401)})
    monkeypatch.setattr(instagram, "_session", lambda proxy: fake)
    with pytest.raises(models.HashtagError) as e:
        instagram.scrape("kampanyeku")
    assert e.value.status == 401


# --------------------------------------------------------------------------- #
# YouTube + tracker
# --------------------------------------------------------------------------- #
def _fake_youtube(monkeypatch):
    feed = {"entries": [
        {"id": "aaaaaaaaaaa", "url": "https://www.youtube.com/shorts/aaaaaaaaaaa", "title": "Short #kampanyeku", "view_count": 700},
        {"id": "bbbbbbbbbbb", "title": "Video", "view_count": 300},
    ]}
    video = {"id": "aaaaaaaaaaa", "webpage_url": "https://www.youtube.com/shorts/aaaaaaaaaaa", "title": "Short",
             "description": "desc #kampanyeku", "upload_date": "20251201", "view_count": 700, "like_count": 70,
             "comment_count": 7, "channel": "Chan", "uploader_id": "@chan", "channel_id": "UCx"}

    def fake_extract(url, **opts):
        if "/hashtag/" in url:
            return feed
        if url.endswith("bbbbbbbbbbb"):
            raise yt.ScrapeError("Video or channel not found.", 404)
        return video

    yt.clear_cache()
    monkeypatch.setattr(yt, "_extract", fake_extract)


def test_youtube_hashtag_enrich(monkeypatch):
    _fake_youtube(monkeypatch)
    posts = ht_youtube.scrape("kampanyeku", limit=10)
    assert posts[0]["metrics"]["likes"] == 70 and posts[0]["type"] == "short"
    assert posts[0]["hashtags"] == ["kampanyeku"]
    assert posts[1]["metrics"]["views"] == 300  # enrich failed: kept the feed row


def test_track_merges_and_keeps_errors(monkeypatch):
    _fake_youtube(monkeypatch)
    monkeypatch.setattr(tiktok, "scrape", lambda tag, limit, **kw: {
        "challenge": {"title": tag}, "posts": [tiktok.normalize_item(tiktok_item(i)) for i in range(2)]})
    monkeypatch.delenv("INSTAGRAM_SESSIONID", raising=False)
    monkeypatch.delenv("INSTAGRAM_COOKIES", raising=False)

    report = ht.track("#KampanyeKu", platforms=["tiktok", "instagram", "youtube", "threads"], strict=True)
    assert report["hashtag"] == "kampanyeku"
    assert report["summary"]["per_platform"] == {"tiktok": 2, "youtube": 1}
    assert report["errors"]["instagram"]["status"] == 401
    assert report["errors"]["threads"]["status"] == 501
    assert report["platform_info"]["tiktok"]["challenge"]["title"] == "kampanyeku"
    dates = [p["published_at"] for p in report["posts"]]
    assert dates == sorted(dates, reverse=True)

    csv_text = yt.to_csv({"items": report["posts"]})
    assert "metrics.views" in csv_text.splitlines()[0]


def test_hashtag_endpoints(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.routers.scrape import router

    _fake_youtube(monkeypatch)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)

    r = client.get("/api/scrape/hashtag/youtube", params={"tag": "kampanyeku"})
    assert r.status_code == 200 and r.json()["summary"]["posts"] == 2

    r = client.get("/api/scrape/hashtag", params={"tag": "kampanyeku", "platforms": "youtube", "format": "csv"})
    assert r.status_code == 200 and "metrics.views" in r.text

    assert client.get("/api/scrape/hashtag/threads", params={"tag": "x"}).status_code == 501
    assert client.get("/api/scrape/hashtag/youtube", params={"tag": "bad-tag!"}).status_code == 400

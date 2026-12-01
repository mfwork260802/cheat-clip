"""Command line for the hashtag tracker.

  python -m backend.scrapers.hashtag namakampanye
  python -m backend.scrapers.hashtag namakampanye -p tiktok,instagram --limit 200 --since 2026-11-01 --strict --csv hasil.csv
"""
import argparse
import json
import sys
from pathlib import Path

try:  # read backend/.env and ./.env (cookies, proxy) like the web app does
    from dotenv import load_dotenv
    _root = Path(__file__).resolve().parents[2]
    load_dotenv(_root / ".env")
    load_dotenv(_root.parent / ".env")
except ImportError:
    pass

from backend.scrapers.hashtag import PLATFORMS, track
from backend.scrapers.youtube import to_csv


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m backend.scrapers.hashtag", description="Track a hashtag across platforms.")
    ap.add_argument("tag", help="Hashtag, with or without #")
    ap.add_argument("-p", "--platforms", default=",".join(PLATFORMS), help="Comma list: tiktok,instagram,youtube")
    ap.add_argument("--limit", type=int, default=50, help="Max posts per platform (default 50)")
    ap.add_argument("--since", help="Only posts on/after this date, e.g. 2026-11-01")
    ap.add_argument("--until", help="Only posts on/before this date")
    ap.add_argument("--strict", action="store_true", help="Keep only posts whose caption contains the exact #tag")
    ap.add_argument("--no-youtube-enrich", action="store_true", help="Faster YouTube: skip likes/comments/date per video")
    ap.add_argument("--instagram-tab", choices=("recent", "top"), default="recent")
    ap.add_argument("--csv", metavar="FILE", help="Save posts as CSV (opens in Excel / Google Sheets)")
    ap.add_argument("--json", metavar="FILE", help="Save the full report as JSON")
    ap.add_argument("--dump-raw", metavar="DIR", help="Save raw platform responses (for debugging)")
    a = ap.parse_args(argv)

    report = track(
        a.tag,
        platforms=a.platforms.split(","),
        limit=a.limit,
        since=a.since,
        until=a.until,
        strict=a.strict,
        youtube_enrich=not a.no_youtube_enrich,
        instagram_tab=a.instagram_tab,
        dump_dir=a.dump_raw,
    )

    s = report["summary"]
    print(f"#{report['hashtag']}: {s['posts']} posts from {s['creators']} creators  {s['per_platform']}", file=sys.stderr)
    t = s["totals"]
    print(f"views {t['views']:,}  likes {t['likes']:,}  comments {t['comments']:,}  shares {t['shares']:,}  "
          f"engagement {s['engagement_rate_percent'] if s['engagement_rate_percent'] is not None else '-'}%", file=sys.stderr)
    for platform, err in report["errors"].items():
        print(f"[{platform}] {err['message']}", file=sys.stderr)

    if a.csv:
        with open(a.csv, "w", encoding="utf-8-sig", newline="") as f:
            f.write(to_csv({"items": report["posts"]}))
        print(f"Saved CSV to {a.csv}", file=sys.stderr)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"Saved JSON to {a.json}", file=sys.stderr)
    if not a.csv and not a.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["posts"] or not report["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())

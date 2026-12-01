"""Social media scrapers.

Each platform lives in its own module and exposes plain functions that return
JSON-friendly dicts, so the same code powers the HTTP API (backend/routers/scrape.py)
and the command line (python -m backend.scrapers.youtube ...).

Platforms:
  - youtube: video, channel, playlist, search, comments (no API key, uses yt-dlp)
"""

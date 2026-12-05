"""RSS and Atom feed collector (GeekNews, Android Dev Blog, Kotlin, ProAndroidDev, Tech media)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import feedparser
import httpx

from newspodcast.collectors.base import (
    USER_AGENT,
    make_item_id,
    normalize_url,
    parse_datetime,
    strip_html,
)
from newspodcast.config import SourceConfig
from newspodcast.models import NewsItem

logger = logging.getLogger(__name__)


async def fetch_rss_source(
    client: httpx.AsyncClient,
    source: SourceConfig,
    cutoff: datetime,
    limit: int = 40,
) -> list[NewsItem]:
    """Fetch and parse an RSS/Atom feed, returning items published at or after cutoff."""
    try:
        resp = await client.get(
            source.url,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
            timeout=20.0,
        )
        resp.raise_for_status()
    except Exception as exc:
        logger.warning("Failed to fetch RSS source %s (%s): %s", source.name, source.url, exc)
        return []

    parsed = feedparser.parse(resp.text)
    items: list[NewsItem] = []

    for entry in parsed.entries[:limit]:
        title = strip_html(entry.get("title", ""))
        link = entry.get("link", "").strip()
        if not title or not link:
            continue

        published_at = (
            parse_datetime(entry.get("published_parsed"))
            or parse_datetime(entry.get("updated_parsed"))
            or parse_datetime(entry.get("published"))
            or parse_datetime(entry.get("updated"))
        )
        if published_at is None:
            published_at = datetime.now(timezone.utc)

        if published_at < cutoff:
            continue

        raw_summary = ""
        if entry.get("content") and isinstance(entry["content"], list):
            raw_summary = entry["content"][0].get("value", "")
        if not raw_summary:
            raw_summary = entry.get("summary", "") or entry.get("description", "")

        summary = strip_html(raw_summary)[:1500]
        canonical = normalize_url(link)
        items.append(
            NewsItem(
                id=make_item_id(canonical, title),
                title=title,
                url=link,
                canonical_url=canonical,
                source=source.name,
                track_hint=source.track_hint,
                published_at=published_at,
                summary=summary,
            )
        )

    return items

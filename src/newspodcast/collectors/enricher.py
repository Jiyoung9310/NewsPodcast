"""Orchestration for concurrent news collection and full-text article enrichment."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import httpx
import trafilatura

from newspodcast.collectors.base import USER_AGENT, deduplicate_items
from newspodcast.collectors.hackernews import fetch_hn_comments, fetch_hn_stories
from newspodcast.collectors.reddit import fetch_reddit_androiddev
from newspodcast.collectors.rss import fetch_rss_source
from newspodcast.config import AppConfig, SourceConfig
from newspodcast.models import NewsItem

logger = logging.getLogger(__name__)


async def collect_all_news(
    config: AppConfig,
    android_lookback_hours: int | None = None,
    general_lookback_hours: int | None = None,
    client: httpx.AsyncClient | None = None,
) -> list[NewsItem]:
    """Collect recent items across all enabled sources and deduplicate."""
    now = datetime.now(timezone.utc)
    android_hours = android_lookback_hours or config.tracks["android"].lookback_hours
    general_hours = general_lookback_hours or config.tracks["ai-tech"].lookback_hours

    android_cutoff = now - timedelta(hours=android_hours)
    general_cutoff = now - timedelta(hours=general_hours)

    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(follow_redirects=True, timeout=20.0)

    try:
        tasks = []
        for source in config.sources:
            if not source.enabled:
                continue
            cutoff = android_cutoff if source.track_hint == "android" else general_cutoff
            hours = android_hours if source.track_hint == "android" else general_hours
            tasks.append(_fetch_source(client, source, cutoff, hours))

        results = await asyncio.gather(*tasks, return_exceptions=True)
        collected: list[NewsItem] = []
        for res in results:
            if isinstance(res, Exception):
                logger.warning("Collector task raised unexpected error: %s", res)
                continue
            collected.extend(res)
        return deduplicate_items(collected)
    finally:
        if owns_client:
            await client.aclose()


async def _fetch_source(
    client: httpx.AsyncClient,
    source: SourceConfig,
    cutoff: datetime,
    lookback_hours: int,
) -> list[NewsItem]:
    if source.type == "rss":
        return await fetch_rss_source(client, source, cutoff)
    if source.type == "hackernews":
        return await fetch_hn_stories(client, source, cutoff)
    if source.type == "reddit":
        return await fetch_reddit_androiddev(client, source, cutoff, lookback_hours=lookback_hours)
    logger.warning("Unknown source type: %s", source.type)
    return []


async def enrich_articles(
    items: list[NewsItem],
    max_chars: int = 5000,
    client: httpx.AsyncClient | None = None,
) -> list[NewsItem]:
    """Fetch full article text via trafilatura and top HN comments for selected items."""
    if not items:
        return items

    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(follow_redirects=True, timeout=15.0)

    sem = asyncio.Semaphore(5)

    async def _enrich_one(item: NewsItem) -> NewsItem:
        updated = item.model_copy(deep=True)
        async with sem:
            if not updated.full_text and updated.url and "reddit.com" not in updated.url:
                try:
                    resp = await client.get(
                        updated.url,
                        headers={"User-Agent": USER_AGENT},
                        follow_redirects=True,
                        timeout=15.0,
                    )
                    if resp.status_code == 200 and "html" in resp.headers.get("content-type", "text/html").lower():
                        extracted = trafilatura.extract(
                            resp.text,
                            include_comments=False,
                            include_tables=False,
                        )
                        if extracted:
                            updated.full_text = extracted.strip()[:max_chars]
                except Exception as exc:
                    logger.debug("Article extraction skipped for %s: %s", updated.url, exc)

            if updated.external_id and not updated.comments:
                updated.comments = await fetch_hn_comments(client, updated.external_id, max_comments=5)

            if not updated.full_text:
                updated.full_text = updated.summary[:max_chars]
        return updated

    try:
        enriched = await asyncio.gather(*(_enrich_one(i) for i in items))
        return list(enriched)
    finally:
        if owns_client:
            await client.aclose()

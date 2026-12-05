"""Hacker News Algolia Search API collector with top comment fetching."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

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


async def fetch_hn_stories(
    client: httpx.AsyncClient,
    source: SourceConfig,
    cutoff: datetime,
    limit: int = 25,
) -> list[NewsItem]:
    """Fetch top recent Hacker News stories since cutoff using Algolia search API."""
    cutoff_ts = int(cutoff.timestamp())
    params = {
        "tags": "story",
        "numericFilters": f"created_at_i>{cutoff_ts}",
        "hitsPerPage": str(limit),
    }
    try:
        resp = await client.get(
            source.url,
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=20.0,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:
        logger.warning("Failed to fetch Hacker News (%s): %s", source.url, exc)
        return []

    items: list[NewsItem] = []
    for hit in payload.get("hits", []):
        title = strip_html(hit.get("title", ""))
        object_id = str(hit.get("objectID", "")).strip()
        url = (hit.get("url") or "").strip()
        if not url and object_id:
            url = f"https://news.ycombinator.com/item?id={object_id}"
        if not title or not url:
            continue

        published_at = parse_datetime(hit.get("created_at_i")) or datetime.now(timezone.utc)
        if published_at < cutoff:
            continue

        points = int(hit.get("points") or 0)
        num_comments = int(hit.get("num_comments") or 0)
        story_text = strip_html(hit.get("story_text"))
        summary = story_text[:1200] if story_text else f"Hacker News points: {points}, comments: {num_comments}"
        canonical = normalize_url(url)

        items.append(
            NewsItem(
                id=make_item_id(canonical, title),
                title=title,
                url=url,
                canonical_url=canonical,
                source=source.name,
                track_hint=source.track_hint,
                published_at=published_at,
                summary=summary,
                points=points,
                external_id=object_id or None,
            )
        )

    items.sort(key=lambda x: x.points, reverse=True)
    return items[:limit]


async def fetch_hn_comments(
    client: httpx.AsyncClient,
    object_id: str,
    max_comments: int = 5,
) -> list[str]:
    """Fetch top-level comments for a Hacker News item from Algolia items API."""
    if not object_id:
        return []
    url = f"https://hn.algolia.com/api/v1/items/{object_id}"
    try:
        resp = await client.get(url, headers={"User-Agent": USER_AGENT}, timeout=15.0)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        logger.warning("Failed to fetch HN comments for %s: %s", object_id, exc)
        return []

    comments: list[str] = []
    for child in data.get("children", []):
        text = strip_html(child.get("text"))
        if len(text) < 20:
            continue
        author = child.get("author") or "anon"
        comments.append(f"[{author}] {text[:400]}")
        if len(comments) >= max_comments:
            break
    return comments

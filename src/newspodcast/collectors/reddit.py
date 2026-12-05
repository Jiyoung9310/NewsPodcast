"""Reddit r/androiddev collector with JSON primary and RSS fallback."""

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


async def fetch_reddit_androiddev(
    client: httpx.AsyncClient,
    source: SourceConfig,
    cutoff: datetime,
    lookback_hours: int = 168,
    limit: int = 25,
) -> list[NewsItem]:
    """Fetch top posts from r/androiddev via JSON API, falling back to RSS if blocked."""
    timeframe = "week" if lookback_hours > 36 else "day"
    headers = {"User-Agent": USER_AGENT}

    try:
        resp = await client.get(
            source.url,
            params={"t": timeframe, "limit": str(limit)},
            headers=headers,
            follow_redirects=True,
            timeout=20.0,
        )
        if resp.status_code == 200:
            return _parse_reddit_json(resp.json(), source, cutoff)
        logger.info("Reddit JSON returned status %s, trying RSS fallback", resp.status_code)
    except Exception as exc:
        logger.info("Reddit JSON failed (%s), trying RSS fallback", exc)

    rss_url = "https://www.reddit.com/r/androiddev/.rss"
    try:
        rss_resp = await client.get(
            rss_url,
            params={"t": timeframe},
            headers=headers,
            follow_redirects=True,
            timeout=20.0,
        )
        rss_resp.raise_for_status()
        return _parse_reddit_rss(rss_resp.text, source, cutoff, limit)
    except Exception as exc:
        logger.warning("Failed to fetch Reddit source %s: %s", source.name, exc)
        return []


def _parse_reddit_json(payload: dict, source: SourceConfig, cutoff: datetime) -> list[NewsItem]:
    items: list[NewsItem] = []
    children = payload.get("data", {}).get("children", [])
    for child in children:
        post = child.get("data", {})
        if post.get("stickied"):
            continue
        title = strip_html(post.get("title", ""))
        permalink = post.get("permalink", "")
        url = (post.get("url") or "").strip()
        if not url or url.startswith("/r/"):
            url = f"https://www.reddit.com{permalink}" if permalink else ""
        if not title or not url:
            continue

        published_at = parse_datetime(post.get("created_utc")) or datetime.now(timezone.utc)
        if published_at < cutoff:
            continue

        selftext = strip_html(post.get("selftext", ""))
        score = int(post.get("score") or 0)
        num_comments = int(post.get("num_comments") or 0)
        summary = selftext[:1400] if selftext else f"r/androiddev score: {score}, comments: {num_comments}"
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
                points=score,
            )
        )
    return items


def _parse_reddit_rss(xml_text: str, source: SourceConfig, cutoff: datetime, limit: int) -> list[NewsItem]:
    parsed = feedparser.parse(xml_text)
    items: list[NewsItem] = []
    for entry in parsed.entries[:limit]:
        title = strip_html(entry.get("title", ""))
        link = (entry.get("link") or "").strip()
        if not title or not link:
            continue
        published_at = (
            parse_datetime(entry.get("published_parsed"))
            or parse_datetime(entry.get("updated_parsed"))
            or datetime.now(timezone.utc)
        )
        if published_at < cutoff:
            continue
        summary = strip_html(entry.get("summary", ""))[:1400]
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

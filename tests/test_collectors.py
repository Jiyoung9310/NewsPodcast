"""Tests for RSS, Hacker News, Reddit collectors, URL normalization, and deduplication."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx

from newspodcast.collectors.base import deduplicate_items, normalize_url
from newspodcast.collectors.hackernews import fetch_hn_comments, fetch_hn_stories
from newspodcast.collectors.reddit import fetch_reddit_androiddev
from newspodcast.collectors.rss import fetch_rss_source
from newspodcast.config import SourceConfig
from newspodcast.models import NewsItem


def test_normalize_url_strips_tracking_and_trailing_slash() -> None:
    raw = "HTTPS://www.Example.com/blog/post/?utm_source=hn&utm_medium=web&id=42&fbclid=abc#section"
    assert normalize_url(raw) == "https://example.com/blog/post?id=42"


@pytest.mark.asyncio
async def test_fetch_rss_filters_old_entries() -> None:
    now = datetime.now(timezone.utc)
    recent_str = (now - timedelta(hours=3)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    old_str = (now - timedelta(hours=40)).strftime("%a, %d %b %Y %H:%M:%S +0000")

    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>Test Feed</title>
        <item>
          <title>Jetpack Compose 2.0 Released</title>
          <link>https://android-developers.googleblog.com/compose-2?utm_source=rss</link>
          <pubDate>{recent_str}</pubDate>
          <description><![CDATA[<p>Major Compose performance boost.</p>]]></description>
        </item>
        <item>
          <title>Old Android Article</title>
          <link>https://android-developers.googleblog.com/old</link>
          <pubDate>{old_str}</pubDate>
          <description>Too old</description>
        </item>
      </channel>
    </rss>"""

    src = SourceConfig(
        name="Android Developers Blog",
        type="rss",
        url="https://android-developers.googleblog.com/feeds/posts/default",
        track_hint="android",
    )

    with respx.mock:
        respx.get(src.url).mock(return_value=httpx.Response(200, text=rss_xml))
        async with httpx.AsyncClient() as client:
            items = await fetch_rss_source(client, src, cutoff=now - timedelta(hours=24))

    assert len(items) == 1
    assert items[0].title == "Jetpack Compose 2.0 Released"
    assert items[0].canonical_url == "https://android-developers.googleblog.com/compose-2"
    assert items[0].track_hint == "android"


@pytest.mark.asyncio
async def test_fetch_hn_stories_and_comments() -> None:
    now = datetime.now(timezone.utc)
    recent_ts = int((now - timedelta(hours=4)).timestamp())
    old_ts = int((now - timedelta(hours=48)).timestamp())

    search_payload = {
        "hits": [
            {
                "objectID": "12345",
                "title": "New AI Coding Agent Benchmark",
                "url": "https://example.org/agent-bench?ref=hn",
                "created_at_i": recent_ts,
                "points": 320,
                "num_comments": 85,
            },
            {
                "objectID": "99999",
                "title": "Stale HN Post",
                "url": "https://example.org/stale",
                "created_at_i": old_ts,
                "points": 500,
            },
        ]
    }
    item_payload = {
        "children": [
            {"author": "dev1", "text": "<p>Great benchmark methodology and reproducible results.</p>"},
            {"author": "dev2", "text": "short"},
            {"author": "dev3", "text": "<p>Curious how it performs on Kotlin multiplatform repos.</p>"},
        ]
    }

    src = SourceConfig(
        name="Hacker News",
        type="hackernews",
        url="https://hn.algolia.com/api/v1/search",
        track_hint="general",
    )

    with respx.mock:
        respx.get(src.url).mock(return_value=httpx.Response(200, json=search_payload))
        respx.get("https://hn.algolia.com/api/v1/items/12345").mock(
            return_value=httpx.Response(200, json=item_payload)
        )
        async with httpx.AsyncClient() as client:
            stories = await fetch_hn_stories(client, src, cutoff=now - timedelta(hours=24))
            comments = await fetch_hn_comments(client, stories[0].external_id or "")

    assert len(stories) == 1
    assert stories[0].points == 320
    assert stories[0].canonical_url == "https://example.org/agent-bench"
    assert len(comments) == 2
    assert "[dev1]" in comments[0]


@pytest.mark.asyncio
async def test_reddit_json_fallback_to_rss() -> None:
    now = datetime.now(timezone.utc)
    recent_str = (now - timedelta(hours=5)).strftime("%a, %d %b %Y %H:%M:%S +0000")
    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <item>
          <title>Gradle 9 build speed tips</title>
          <link>https://www.reddit.com/r/androiddev/comments/abc123/gradle_9/</link>
          <pubDate>{recent_str}</pubDate>
          <description>Configuration cache wins</description>
        </item>
      </channel>
    </rss>"""

    src = SourceConfig(
        name="r/androiddev",
        type="reddit",
        url="https://www.reddit.com/r/androiddev/top.json",
        track_hint="android",
    )

    with respx.mock:
        respx.get(src.url).mock(return_value=httpx.Response(403))
        respx.get("https://www.reddit.com/r/androiddev/.rss").mock(
            return_value=httpx.Response(200, text=rss_xml)
        )
        async with httpx.AsyncClient() as client:
            items = await fetch_reddit_androiddev(client, src, cutoff=now - timedelta(hours=48))

    assert len(items) == 1
    assert items[0].title == "Gradle 9 build speed tips"


def test_deduplicate_items_merges_cross_source() -> None:
    now = datetime.now(timezone.utc)
    a = NewsItem(
        id="1",
        title="Kotlin 2.3 Released",
        url="https://kotlinlang.org/2-3?utm_source=gn",
        canonical_url="https://kotlinlang.org/2-3",
        source="GeekNews",
        track_hint="general",
        published_at=now - timedelta(hours=2),
        summary="Short summary",
        points=10,
    )
    b = NewsItem(
        id="2",
        title="Kotlin 2.3 Released",
        url="https://kotlinlang.org/2-3",
        canonical_url="https://kotlinlang.org/2-3",
        source="Kotlin Blog",
        track_hint="android",
        published_at=now - timedelta(hours=1),
        summary="Much longer official release announcement with migration guide details.",
        points=45,
    )

    merged = deduplicate_items([a, b])
    assert len(merged) == 1
    assert merged[0].track_hint == "android"
    assert merged[0].points == 45
    assert "Kotlin Blog" in merged[0].also_seen_on
    assert "migration guide" in merged[0].summary

"""Shared utilities for URL normalization, datetime parsing, HTML stripping, and deduplication."""

from __future__ import annotations

import hashlib
import html
import re
import time
from calendar import timegm
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from dateutil import parser as dateutil_parser

from newspodcast.models import NewsItem

TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "ref",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "source",
}

USER_AGENT = "NewsPodcastBot/0.1 (+https://github.com/local/newspodcast)"
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_TITLE_NORM_RE = re.compile(r"[^a-z0-9가-힣]+")


def normalize_url(url: str) -> str:
    """Normalize URL by stripping tracking query parameters, fragments, and trailing slashes."""
    if not url:
        return ""
    parsed = urlparse(url.strip())
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = parsed.path.rstrip("/") or "/"
    filtered_qs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in TRACKING_PARAMS and not k.lower().startswith("utm_")
    ]
    query = urlencode(sorted(filtered_qs))
    return urlunparse((scheme, netloc, path, "", query, ""))


def make_item_id(canonical_url: str, title: str) -> str:
    digest = hashlib.sha256(f"{canonical_url}|{title}".encode("utf-8")).hexdigest()
    return digest[:12]


def strip_html(raw: str | None) -> str:
    if not raw:
        return ""
    text = _TAG_RE.sub(" ", raw)
    text = html.unescape(text)
    return _WS_RE.sub(" ", text).strip()


def parse_datetime(value: str | time.struct_time | int | float | None) -> datetime | None:
    """Convert feedparser struct_time, epoch timestamp, or ISO/RFC string into UTC-aware datetime."""
    if value is None:
        return None
    if isinstance(value, time.struct_time):
        return datetime.fromtimestamp(timegm(value), tz=timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            dt = dateutil_parser.parse(s)
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            return None
    return None


def _normalize_title_key(title: str) -> str:
    return _TITLE_NORM_RE.sub("", title.lower())


def deduplicate_items(items: list[NewsItem]) -> list[NewsItem]:
    """Merge duplicate items sharing canonical_url or normalized title."""
    by_url: dict[str, NewsItem] = {}
    by_title: dict[str, str] = {}

    for item in items:
        norm_url = item.canonical_url or normalize_url(item.url)
        title_key = _normalize_title_key(item.title)

        existing_key: str | None = None
        if norm_url in by_url:
            existing_key = norm_url
        elif title_key and len(title_key) >= 12 and title_key in by_title:
            existing_key = by_title[title_key]

        if existing_key is None:
            copied = item.model_copy(deep=True)
            copied.canonical_url = norm_url
            by_url[norm_url] = copied
            if title_key and len(title_key) >= 12:
                by_title[title_key] = norm_url
            continue

        target = by_url[existing_key]
        if item.source != target.source and item.source not in target.also_seen_on:
            target.also_seen_on.append(item.source)
        if item.track_hint == "android":
            target.track_hint = "android"
        if len(item.summary) > len(target.summary):
            target.summary = item.summary
        if len(item.full_text) > len(target.full_text):
            target.full_text = item.full_text
        target.points = max(target.points, item.points)
        if item.comments and not target.comments:
            target.comments = list(item.comments)
        if item.published_at > target.published_at:
            target.published_at = item.published_at

    return list(by_url.values())

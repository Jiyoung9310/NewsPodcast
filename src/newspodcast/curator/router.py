"""Deterministic topic routing (android vs ai-tech) and priority scoring."""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone

from newspodcast.config import AppConfig
from newspodcast.models import NewsItem, TopicType


def _contains_keyword(haystack: str, keyword: str) -> bool:
    kw = keyword.lower().strip()
    if not kw:
        return False
    # Use word boundary for short ASCII tokens like 'kmp', 'adb', 'apk', 'ai'
    if kw.isascii() and len(kw) <= 4 and " " not in kw:
        return re.search(rf"\b{re.escape(kw)}\b", haystack) is not None
    return kw in haystack


def classify_topic(item: NewsItem, config: AppConfig) -> TopicType:
    """Route an item deterministically to 'android' or 'ai-tech' with zero overlap."""
    if item.track_hint == "android":
        return "android"

    text = f"{item.title} {item.summary}".lower()
    for kw in config.routing.android_strong_keywords:
        if _contains_keyword(text, kw):
            return "android"
    return "ai-tech"


def compute_priority_score(item: NewsItem, config: AppConfig, now: datetime | None = None) -> float:
    """Compute heuristic ranking score incorporating source weight, keywords, points, and recency."""
    now = now or datetime.now(timezone.utc)
    source_weights = {s.name: s.weight for s in config.sources}
    base_weight = source_weights.get(item.source, 1.0)

    text = f"{item.title} {item.summary}".lower()
    android_hits = sum(1 for kw in config.routing.android_strong_keywords if _contains_keyword(text, kw))
    ai_hits = sum(1 for kw in config.routing.ai_keywords if _contains_keyword(text, kw))

    cross_source_bonus = len(item.also_seen_on) * 1.5
    points_bonus = math.log1p(max(item.points, 0)) * 0.45

    age_hours = max((now - item.published_at).total_seconds() / 3600.0, 0.0)
    recency_bonus = max(0.0, 1.0 - (age_hours / 168.0)) * 0.8

    keyword_bonus = (min(android_hits, 4) * 0.6) if item.routed_topic == "android" else (min(ai_hits, 4) * 0.45)

    return round(base_weight * 2.0 + keyword_bonus + cross_source_bonus + points_bonus + recency_bonus, 3)


def route_and_score(
    items: list[NewsItem],
    config: AppConfig,
    now: datetime | None = None,
) -> dict[TopicType, list[NewsItem]]:
    """Route items into 'android' and 'ai-tech' buckets and sort descending by priority_score."""
    buckets: dict[TopicType, list[NewsItem]] = {"android": [], "ai-tech": []}
    for item in items:
        copied = item.model_copy(deep=True)
        topic = classify_topic(copied, config)
        copied.routed_topic = topic
        copied.priority_score = compute_priority_score(copied, config, now=now)
        buckets[topic].append(copied)

    for topic in buckets:
        buckets[topic].sort(key=lambda x: (x.priority_score, x.published_at), reverse=True)
    return buckets

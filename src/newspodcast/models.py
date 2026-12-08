"""Shared Pydantic data models for the podcast pipeline."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

TopicType = Literal["android", "ai-tech"]


class NewsItem(BaseModel):
    id: str
    title: str
    url: str
    canonical_url: str
    source: str
    track_hint: Literal["android", "general"] = "general"
    routed_topic: TopicType | None = None
    published_at: datetime
    summary: str = ""
    full_text: str = ""
    points: int = 0
    comments: list[str] = Field(default_factory=list)
    priority_score: float = 0.0
    also_seen_on: list[str] = Field(default_factory=list)
    external_id: str | None = None


class ChapterPlan(BaseModel):
    chapter_index: int = Field(description="1-based chapter index")
    title: str = Field(description="Short Korean chapter title")
    article_ids: list[str] = Field(description="List of selected NewsItem IDs assigned to this chapter")
    key_points: list[str] = Field(description="Key discussion points for the hosts")
    target_chars: int = Field(description="Target Korean character count for this chapter")


class EpisodeOutline(BaseModel):
    episode_title: str = Field(description="Catchy, informative Korean episode title")
    episode_summary: str = Field(description="2-3 sentence Korean summary of the episode")
    chapters: list[ChapterPlan] = Field(description="Ordered list of episode chapters")


class DialogueTurn(BaseModel):
    speaker: Literal["host", "expert"] = Field(description="Speaker role: host or expert")
    text: str = Field(description="Natural spoken Korean dialogue only; NO speaker name prefix, NO markdown, NO raw URLs")
    style: str = Field(default="natural, conversational", description="Short English delivery style cue for TTS")


class ChapterScript(BaseModel):
    chapter_index: int
    title: str
    turns: list[DialogueTurn]
    referenced_article_ids: list[str] = Field(default_factory=list)


class ChapterTimestamp(BaseModel):
    chapter_index: int
    title: str
    start_seconds: float
    duration_seconds: float


class ArticleRef(BaseModel):
    id: str
    title: str
    url: str
    source: str


class EpisodeMetadata(BaseModel):
    topic: TopicType
    date: str
    episode_title: str
    episode_summary: str
    audio_filename: str
    audio_url: str | None = None
    script_url: str | None = None
    transcript_vtt_url: str | None = None
    transcript_txt_url: str | None = None
    audio_size_bytes: int
    duration_seconds: float
    tts_engine: str
    guid_suffix: str | None = None
    chapters: list[ChapterTimestamp]
    articles: list[ArticleRef]
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

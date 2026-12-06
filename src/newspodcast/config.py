"""Configuration models and loader for newspodcast."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field


class LLMConfig(BaseModel):
    model: str = "gemini-3.8-flash"
    fallback_models: list[str] = Field(
        default_factory=lambda: ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    )


def disable_interactions_retry(client: object) -> None:
    """Disable google-genai's built-in Retry-After sleep so our code handles fallback/backoff."""
    interactions = getattr(client, "interactions", None)
    sdk_cfg = getattr(interactions, "sdk_configuration", None)
    retry_cfg = getattr(sdk_cfg, "retry_config", None)
    if retry_cfg is not None and hasattr(retry_cfg, "strategy"):
        retry_cfg.strategy = "none"


class TTSConfig(BaseModel):
    default_engine: Literal["gemini", "gemini-lite", "edge"] = "gemini"
    gemini_model: str = "gemini-3.8-flash-tts"
    gemini_lite_model: str = "gemini-3.8-flash-lite-tts"
    max_chunk_chars: int = 1100
    chunk_delay_seconds: float = 12.0
    enable_fallback: bool = True
    host_voice_gemini: str = "en-us-jori"
    expert_voice_gemini: str = "en-us-mako"
    host_voice_edge: str = "ko-KR-SunHiNeural"
    expert_voice_edge: str = "ko-KR-InJoonNeural"


class HostsConfig(BaseModel):
    host_name: str = "민지"
    expert_name: str = "준호"


class TrackConfig(BaseModel):
    title: str
    description: str
    target_minutes: int
    lookback_hours: int
    min_articles: int = 1
    chars_per_minute: int = 430


class SourceConfig(BaseModel):
    name: str
    type: Literal["rss", "hackernews", "reddit"]
    url: str
    track_hint: Literal["android", "general"] = "general"
    weight: float = 1.0
    enabled: bool = True


class RoutingConfig(BaseModel):
    android_strong_keywords: list[str] = Field(default_factory=list)
    ai_keywords: list[str] = Field(default_factory=list)


class FeedConfig(BaseModel):
    base_url: str = "http://localhost:8765"
    author: str = "NewsPodcast AI"
    owner_email: str = ""
    language: str = "ko"
    combined_title: str = "데일리 안드로이드 & AI·테크 팟캐스트"
    combined_description: str = "안드로이드 최신 근황과 AI·개발자·글로벌 테크 트렌드 통합 피드"


class AppConfig(BaseModel):
    llm: LLMConfig = Field(default_factory=LLMConfig)
    tts: TTSConfig = Field(default_factory=TTSConfig)
    hosts: HostsConfig = Field(default_factory=HostsConfig)
    tracks: dict[Literal["android", "ai-tech"], TrackConfig]
    sources: list[SourceConfig] = Field(default_factory=list)
    routing: RoutingConfig = Field(default_factory=RoutingConfig)
    feed: FeedConfig = Field(default_factory=FeedConfig)

    # Runtime workspace directories (not required in YAML)
    project_root: Path = Path(".")
    data_dir: Path = Path("data")
    cache_dir: Path = Path("cache")
    output_dir: Path = Path("output")


def load_config(config_path: Path | str | None = None, root_dir: Path | None = None) -> AppConfig:
    """Load YAML config and .env overrides into AppConfig."""
    base_dir = (root_dir or Path.cwd()).resolve()
    load_dotenv(base_dir / ".env", override=False)

    cfg_file = Path(config_path) if config_path else base_dir / "config.yaml"
    if not cfg_file.is_absolute():
        cfg_file = (base_dir / cfg_file).resolve()

    with cfg_file.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    env_base_url = os.getenv("PODCAST_BASE_URL")
    if env_base_url:
        raw.setdefault("feed", {})["base_url"] = env_base_url.rstrip("/")

    env_owner_email = os.getenv("PODCAST_OWNER_EMAIL")
    if env_owner_email:
        raw.setdefault("feed", {})["owner_email"] = env_owner_email.strip()

    cfg = AppConfig.model_validate(raw)
    cfg.project_root = base_dir
    cfg.data_dir = base_dir / "data"
    cfg.cache_dir = base_dir / "cache"
    cfg.output_dir = base_dir / "output"
    return cfg

"""End-to-end pipeline dry-run tests (threshold skip, dual-track generation, and resume cache)."""

from __future__ import annotations

import io
import math
import struct
import wave
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from newspodcast.config import AppConfig, load_config
from newspodcast.models import (
    ChapterPlan,
    ChapterScript,
    DialogueTurn,
    EpisodeOutline,
    NewsItem,
    TopicType,
)
from newspodcast.pipeline import run_topic_pipeline
from newspodcast.storage.history import HistoryStore
from newspodcast.tts.base import TTSEngine


class FakeOutlinePlanner:
    def plan_outline(
        self,
        topic: TopicType,
        candidates: list[NewsItem],
        target_minutes: int,
        config: AppConfig,
    ) -> EpisodeOutline:
        ids = [c.id for c in candidates[:4]]
        return EpisodeOutline(
            episode_title=f"{topic} 데일리 테스트",
            episode_summary="모의 테스트 요약입니다.",
            chapters=[
                ChapterPlan(
                    chapter_index=1,
                    title="오프닝",
                    article_ids=ids[:1],
                    key_points=["핵심 요약"],
                    target_chars=300,
                ),
                ChapterPlan(
                    chapter_index=2,
                    title="딥다이브",
                    article_ids=ids[1:] or ids[:1],
                    key_points=["실무 포인트"],
                    target_chars=400,
                ),
            ],
        )


class FakeScriptWriter:
    def write_episode_scripts(
        self,
        topic: TopicType,
        outline: EpisodeOutline,
        articles_by_id: dict[str, NewsItem],
        config: AppConfig,
    ) -> list[ChapterScript]:
        return [
            ChapterScript(
                chapter_index=ch.chapter_index,
                title=ch.title,
                turns=[
                    DialogueTurn(speaker="host", text=f"{ch.title} 이야기를 시작해볼까요?", style="warm"),
                    DialogueTurn(speaker="expert", text="네, 안드로이드와 AI 개발자 관점에서 핵심을 짚어보겠습니다.", style="calm"),
                ],
                referenced_article_ids=ch.article_ids,
            )
            for ch in outline.chapters
        ]


class CountingFakeTTSEngine(TTSEngine):
    def __init__(self) -> None:
        self.engine_id = "fake-tts"
        self.model_id = "fake-v1"
        self.voices = ("Kore", "Puck")
        self.calls = 0

    def synthesize_chunk(self, turns: list[DialogueTurn]) -> bytes:
        self.calls += 1
        sample_rate = 24000
        n_frames = int(sample_rate * 0.4)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            frames = bytearray()
            for i in range(n_frames):
                val = int(0.1 * 32767 * math.sin(2 * math.pi * 440 * i / sample_rate))
                frames.extend(struct.pack("<h", val))
            wf.writeframes(bytes(frames))
        return buf.getvalue()


def _make_items(topic_hint: str, count: int) -> list[NewsItem]:
    now = datetime.now(timezone.utc)
    return [
        NewsItem(
            id=f"{topic_hint}-{i}",
            title=f"{topic_hint} Article {i}",
            url=f"https://example.com/{topic_hint}/{i}",
            canonical_url=f"https://example.com/{topic_hint}/{i}",
            source="Android Developers Blog" if topic_hint == "android" else "GeekNews",
            track_hint="android" if topic_hint == "android" else "general",
            published_at=now,
            summary=f"Summary {i}",
        )
        for i in range(count)
    ]


def _isolated_config(tmp_path: Path) -> AppConfig:
    cfg = load_config(root_dir=Path("/Users/jiyoung/workspace/NewsPotcast"))
    cfg.project_root = tmp_path
    cfg.data_dir = tmp_path / "data"
    cfg.cache_dir = tmp_path / "cache"
    cfg.output_dir = tmp_path / "output"
    return cfg


def test_android_threshold_skip_preserves_unseen_and_runs_at_four(tmp_path: Path) -> None:
    cfg = _isolated_config(tmp_path)
    planner = FakeOutlinePlanner()
    writer = FakeScriptWriter()
    tts = CountingFakeTTSEngine()

    three_items = _make_items("android", 3)
    skipped = run_topic_pipeline(
        topic="android",
        config=cfg,
        episode_date="2026-12-05",
        prefetched_candidates=three_items,
        llm_planner=planner,
        script_writer=writer,
        tts_engine=tts,
        enrich_fn=lambda x: x,
    )
    assert skipped is None
    assert tts.calls == 0

    # Ensure those 3 articles were NOT marked as seen
    history = HistoryStore(cfg.data_dir / "history.db")
    assert len(history.filter_unseen(three_items, "android")) == 3

    # Add 1 more -> 4 unseen articles -> succeeds!
    four_items = three_items + _make_items("android", 4)[3:]
    meta = run_topic_pipeline(
        topic="android",
        config=cfg,
        episode_date="2026-12-05",
        prefetched_candidates=four_items,
        llm_planner=planner,
        script_writer=writer,
        tts_engine=tts,
        enrich_fn=lambda x: x,
    )
    assert meta is not None
    assert meta.topic == "android"
    assert tts.calls == 2  # 2 chapters -> 2 chunks
    assert len(history.filter_unseen(four_items, "android")) == 0


def test_dual_track_e2e_and_resume_hits_cache(tmp_path: Path) -> None:
    cfg = _isolated_config(tmp_path)
    planner = FakeOutlinePlanner()
    writer = FakeScriptWriter()
    tts = CountingFakeTTSEngine()

    ai_items = _make_items("ai", 3)
    meta_ai = run_topic_pipeline(
        topic="ai-tech",
        config=cfg,
        episode_date="2026-12-05",
        prefetched_candidates=ai_items,
        llm_planner=planner,
        script_writer=writer,
        tts_engine=tts,
        enrich_fn=lambda x: x,
    )
    assert meta_ai is not None
    assert tts.calls == 2

    ep_dir = cfg.output_dir / "episodes" / "ai-tech" / "2026-12-05"
    assert (ep_dir / "episode.mp3").exists()
    assert (ep_dir / "script.md").exists()
    assert (ep_dir / "script.html").exists()
    assert (ep_dir / "transcript.txt").exists()
    assert (ep_dir / "transcript.vtt").exists()
    assert (ep_dir / "shownotes.md").exists()
    assert (ep_dir / "metadata.json").exists()

    # Check all 3 RSS feeds were created
    ai_feed = ET.fromstring((cfg.output_dir / "feed-ai-tech.xml").read_text(encoding="utf-8"))
    all_feed = ET.fromstring((cfg.output_dir / "feed.xml").read_text(encoding="utf-8"))
    assert len(ai_feed.findall("./channel/item")) == 1
    assert len(all_feed.findall("./channel/item")) == 1

    # Re-run with resume=True -> TTS chunk cache should prevent any new TTS calls
    meta_resumed = run_topic_pipeline(
        topic="ai-tech",
        config=cfg,
        episode_date="2026-12-05",
        resume=True,
        llm_planner=planner,
        script_writer=writer,
        tts_engine=tts,
        enrich_fn=lambda x: x,
    )
    assert meta_resumed is not None
    assert tts.calls == 2  # zero additional TTS calls!

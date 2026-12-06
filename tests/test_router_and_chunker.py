"""Tests for dual-track routing, priority scoring, SQLite history, and TTS chunking."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from newspodcast.config import load_config
from newspodcast.curator.router import route_and_score
from newspodcast.models import DialogueTurn, NewsItem
from newspodcast.storage.history import HistoryStore
from newspodcast.tts.base import chunk_turns
from newspodcast.tts.edge_tts_engine import clean_text_for_edge_tts


def test_route_and_score_separates_android_and_ai_tech() -> None:
    cfg = load_config(root_dir=Path("/Users/jiyoung/workspace/NewsPotcast"))
    now = datetime.now(timezone.utc)

    items = [
        NewsItem(
            id="a1",
            title="New Jetpack Compose Compiler Improvements",
            url="https://news.hada.io/topic?id=1",
            canonical_url="https://news.hada.io/topic?id=1",
            source="GeekNews",
            track_hint="general",
            published_at=now,
            summary="안드로이드 컴포즈 컴파일러 성능이 크게 향상되었습니다.",
        ),
        NewsItem(
            id="g1",
            title="Open Source Reasoning Model Benchmark",
            url="https://news.hada.io/topic?id=2",
            canonical_url="https://news.hada.io/topic?id=2",
            source="GeekNews",
            track_hint="general",
            published_at=now,
            summary="New LLM reasoning benchmark and agent evaluation.",
            points=120,
        ),
        NewsItem(
            id="a2",
            title="Official Android Studio Otter Tips",
            url="https://android-developers.googleblog.com/1",
            canonical_url="https://android-developers.googleblog.com/1",
            source="Android Developers Blog",
            track_hint="android",
            published_at=now,
            summary="Profiler and compose preview upgrades.",
        ),
    ]

    buckets = route_and_score(items, cfg, now=now)
    android_ids = {i.id for i in buckets["android"]}
    ai_ids = {i.id for i in buckets["ai-tech"]}

    assert android_ids == {"a1", "a2"}
    assert ai_ids == {"g1"}
    assert android_ids.isdisjoint(ai_ids)
    assert buckets["android"][0].id == "a2"  # higher source weight + android keywords


def test_history_store_tracks_per_topic(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "history.db")
    now = datetime.now(timezone.utc)
    item = NewsItem(
        id="x1",
        title="Sample Item",
        url="https://example.com/1",
        canonical_url="https://example.com/1",
        source="GeekNews",
        published_at=now,
    )

    assert len(store.filter_unseen([item], "android")) == 1
    store.mark_broadcasted([item], "android", "2026-12-05")
    assert len(store.filter_unseen([item], "android")) == 0
    # Unseen on the other topic
    assert len(store.filter_unseen([item], "ai-tech")) == 1


def test_chunk_turns_respects_max_chars_and_splits_long_turn() -> None:
    long_text = "첫 번째 안드로이드 문장입니다. 두 번째 코틀린 문장입니다. 세 번째 컴포즈 문장입니다. 네 번째 그레이들 문장입니다."
    turns = [
        DialogueTurn(speaker="host", text="안녕하세요 오늘 소식 시작할게요.", style="warm"),
        DialogueTurn(speaker="expert", text=long_text, style="calm"),
        DialogueTurn(speaker="host", text="정말 흥미롭네요!", style="curious"),
    ]

    chunks = chunk_turns(turns, max_chars=45)
    assert len(chunks) >= 3
    for chunk in chunks:
        assert sum(len(t.text) for t in chunk) <= 45

    reconstructed = " ".join(t.text for chunk in chunks for t in chunk)
    assert "네 번째 그레이들 문장입니다." in reconstructed
    assert "정말 흥미롭네요!" in reconstructed


def test_clean_text_for_edge_tts_strips_inline_tags() -> None:
    raw = "와, 정말 대단하네요! |어 진짜요?| <laugh> 잠깐만요 <short pause> 이것 좀 보세요."
    assert clean_text_for_edge_tts(raw) == "와, 정말 대단하네요! 잠깐만요 이것 좀 보세요."


def test_config_loads_jori_and_mako_voices() -> None:
    cfg = load_config(root_dir=Path("/Users/jiyoung/workspace/NewsPotcast"))
    assert cfg.tts.host_voice_gemini == "en-us-jori"
    assert cfg.tts.expert_voice_gemini == "en-us-mako"
    assert cfg.tts.chunk_delay_seconds == 12.0
    assert cfg.tts.enable_fallback is True


def test_gemini_tts_falls_back_on_rate_limit() -> None:
    from newspodcast.tts.base import TTSEngine
    from newspodcast.tts.gemini_tts import GeminiTTSEngine

    class _DummyFallback(TTSEngine):
        engine_id = "edge"
        model_id = "edge-tts"
        voices = ("a", "b")

        def synthesize_chunk(self, turns: list[DialogueTurn]) -> bytes:
            return b"RIFF_FALLBACK_WAV"

    class _FailingInteractions:
        def create(self, **kwargs):  # noqa: ANN003, ANN201
            raise RuntimeError("429 RESOURCE_EXHAUSTED")

    class _FakeClient:
        interactions = _FailingInteractions()

    engine = GeminiTTSEngine(
        api_key="test-key",
        max_retries=1,
        chunk_delay_seconds=0.0,
        fallback_engines=[_DummyFallback()],
    )
    engine.client = _FakeClient()  # type: ignore[assignment]

    out = engine.synthesize_chunk([DialogueTurn(speaker="host", text="테스트", style="casual")])
    assert out == b"RIFF_FALLBACK_WAV"


def test_sanitize_turn_text_strips_speaker_prefix() -> None:
    from newspodcast.scriptwriter.generator import sanitize_turn_text

    assert sanitize_turn_text("민지: 안녕하세요!", "민지", "준호") == "안녕하세요!"
    assert sanitize_turn_text("준호 : 맞아요", "민지", "준호") == "맞아요"
    assert sanitize_turn_text("그냥 본문입니다.", "민지", "준호") == "그냥 본문입니다."

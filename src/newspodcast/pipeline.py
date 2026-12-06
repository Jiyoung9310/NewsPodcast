"""End-to-end daily podcast pipeline orchestrator with checkpointing and resume."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from pydantic import TypeAdapter

from newspodcast.audio.mixer import mix_episode_audio
from newspodcast.collectors.enricher import collect_all_news, enrich_articles
from newspodcast.config import AppConfig
from newspodcast.curator.planner import GeminiOutlinePlanner, OutlinePlanner
from newspodcast.curator.router import route_and_score
from newspodcast.feed.rss_builder import rebuild_all_feeds
from newspodcast.models import (
    ArticleRef,
    ChapterScript,
    EpisodeMetadata,
    EpisodeOutline,
    NewsItem,
    TopicType,
)
from newspodcast.scriptwriter.generator import (
    GeminiScriptWriter,
    ScriptWriter,
    render_script_markdown,
    render_shownotes_markdown,
)
from newspodcast.scriptwriter.transcript import (
    render_script_html,
    render_webvtt,
    render_youtube_transcript_txt,
)
from newspodcast.storage.history import HistoryStore
from newspodcast.tts.base import TTSEngine
from newspodcast.tts.edge_tts_engine import EdgeTTSEngine
from newspodcast.tts.gemini_tts import GeminiTTSEngine

logger = logging.getLogger(__name__)
_NEWS_LIST_ADAPTER = TypeAdapter(list[NewsItem])
_CHAPTER_LIST_ADAPTER = TypeAdapter(list[ChapterScript])


def build_tts_engine(tts_mode: str, config: AppConfig) -> TTSEngine:
    edge_engine = EdgeTTSEngine(
        host_voice=config.tts.host_voice_edge,
        expert_voice=config.tts.expert_voice_edge,
    )
    if tts_mode == "edge":
        return edge_engine

    if tts_mode == "gemini-lite":
        fallbacks: list[TTSEngine] = [edge_engine] if config.tts.enable_fallback else []
        return GeminiTTSEngine(
            model_name=config.tts.gemini_lite_model,
            host_voice=config.tts.host_voice_gemini,
            expert_voice=config.tts.expert_voice_gemini,
            chunk_delay_seconds=config.tts.chunk_delay_seconds,
            fallback_engines=fallbacks,
        )

    lite_engine = GeminiTTSEngine(
        model_name=config.tts.gemini_lite_model,
        host_voice=config.tts.host_voice_gemini,
        expert_voice=config.tts.expert_voice_gemini,
        chunk_delay_seconds=config.tts.chunk_delay_seconds,
    )
    gemini_fallbacks: list[TTSEngine] = [lite_engine, edge_engine] if config.tts.enable_fallback else []
    return GeminiTTSEngine(
        model_name=config.tts.gemini_model,
        host_voice=config.tts.host_voice_gemini,
        expert_voice=config.tts.expert_voice_gemini,
        chunk_delay_seconds=config.tts.chunk_delay_seconds,
        fallback_engines=gemini_fallbacks,
    )


async def collect_candidates_by_topic(
    config: AppConfig,
    android_hours: int | None = None,
    ai_hours: int | None = None,
    filter_history: bool = True,
) -> dict[TopicType, list[NewsItem]]:
    """Collect, deduplicate, route, score, and optionally filter already-broadcasted items."""
    raw_items = await collect_all_news(
        config,
        android_lookback_hours=android_hours,
        general_lookback_hours=ai_hours,
    )
    routed = route_and_score(raw_items, config)
    if not filter_history:
        return routed

    history = HistoryStore(config.data_dir / "history.db")
    return {
        "android": history.filter_unseen(routed["android"], "android"),
        "ai-tech": history.filter_unseen(routed["ai-tech"], "ai-tech"),
    }


def run_topic_pipeline(
    topic: TopicType,
    config: AppConfig,
    episode_date: str | None = None,
    tts_mode: str | None = None,
    target_minutes: int | None = None,
    hours_override: int | None = None,
    resume: bool = False,
    force: bool = False,
    prefetched_candidates: list[NewsItem] | None = None,
    llm_planner: OutlinePlanner | None = None,
    script_writer: ScriptWriter | None = None,
    tts_engine: TTSEngine | None = None,
    enrich_fn: Callable[[list[NewsItem]], list[NewsItem]] | None = None,
    status_cb: Callable[[str], None] | None = None,
) -> EpisodeMetadata | None:
    """Execute the full podcast generation pipeline for a single track ('android' or 'ai-tech')."""
    ep_date = episode_date or datetime.now().strftime("%Y-%m-%d")
    track = config.tracks[topic]
    effective_minutes = target_minutes or track.target_minutes
    effective_tts = tts_mode or config.tts.default_engine

    cache_dir = config.cache_dir / topic / ep_date
    cache_dir.mkdir(parents=True, exist_ok=True)
    ep_dir = config.output_dir / "episodes" / topic / ep_date
    ep_dir.mkdir(parents=True, exist_ok=True)

    collected_file = cache_dir / "collected.json"
    outline_file = cache_dir / "outline.json"
    chapters_file = cache_dir / "chapters.json"
    chunks_dir = cache_dir / "chunks"

    def _log(msg: str) -> None:
        logger.info(msg)
        if status_cb:
            status_cb(msg)

    history = HistoryStore(config.data_dir / "history.db")

    # 1. Collect & Filter
    if resume and collected_file.exists():
        _log(f"[{topic}] Resuming from cached candidates: {collected_file}")
        candidates = _NEWS_LIST_ADAPTER.validate_json(collected_file.read_text(encoding="utf-8"))
    else:
        if prefetched_candidates is not None:
            candidates = history.filter_unseen(prefetched_candidates, topic)
        else:
            _log(f"[{topic}] Collecting unseen news candidates...")
            buckets = asyncio.run(
                collect_candidates_by_topic(
                    config,
                    android_hours=hours_override if topic == "android" else None,
                    ai_hours=hours_override if topic == "ai-tech" else None,
                    filter_history=True,
                )
            )
            candidates = buckets[topic]

        if len(candidates) < track.min_articles and not force:
            _log(
                f"[{topic}] Skipped: only {len(candidates)} unseen articles "
                f"(minimum {track.min_articles} required; articles remain unseen for next run)."
            )
            return None

        if not candidates:
            _log(f"[{topic}] Skipped: 0 articles available.")
            return None

        collected_file.write_bytes(_NEWS_LIST_ADAPTER.dump_json(candidates, indent=2))

    if len(candidates) < track.min_articles and not force:
        _log(
            f"[{topic}] Skipped: only {len(candidates)} unseen articles "
            f"(minimum {track.min_articles} required)."
        )
        return None

    # 2. Outline Planning
    planner = llm_planner or GeminiOutlinePlanner()
    if resume and outline_file.exists():
        _log(f"[{topic}] Resuming from cached outline: {outline_file}")
        outline = EpisodeOutline.model_validate_json(outline_file.read_text(encoding="utf-8"))
    else:
        _log(f"[{topic}] Planning episode outline (~{effective_minutes} min) with {config.llm.model}...")
        outline = planner.plan_outline(topic, candidates, effective_minutes, config)
        outline_file.write_text(outline.model_dump_json(indent=2), encoding="utf-8")

    # 3. Enrich Selected Articles
    selected_ids = {aid for ch in outline.chapters for aid in ch.article_ids}
    selected_items = [item for item in candidates if item.id in selected_ids]
    if not selected_items:
        selected_items = candidates[: min(len(candidates), 8)]

    if enrich_fn is not None:
        enriched_items = enrich_fn(selected_items)
    else:
        _log(f"[{topic}] Enriching {len(selected_items)} selected articles...")
        enriched_items = asyncio.run(enrich_articles(selected_items))
    articles_by_id = {item.id: item for item in enriched_items}

    # 4. Script Writing
    writer = script_writer or GeminiScriptWriter()
    if resume and chapters_file.exists():
        _log(f"[{topic}] Resuming from cached scripts: {chapters_file}")
        chapters = _CHAPTER_LIST_ADAPTER.validate_json(chapters_file.read_text(encoding="utf-8"))
    else:
        _log(f"[{topic}] Writing {len(outline.chapters)} chapters of dialogue...")
        chapters = writer.write_episode_scripts(topic, outline, articles_by_id, config)
        chapters_file.write_bytes(_CHAPTER_LIST_ADAPTER.dump_json(chapters, indent=2))

    # 5. TTS Synthesis with per-chunk cache
    engine = tts_engine or build_tts_engine(effective_tts, config)
    _log(f"[{topic}] Synthesizing audio via {engine.engine_id} ({engine.model_id})...")
    chapter_wavs = engine.synthesize_chapters(
        chapters=chapters,
        chunks_dir=chunks_dir,
        max_chunk_chars=config.tts.max_chunk_chars,
        on_chunk_done=lambda ch, part, total, hit: _log(
            f"[{topic}] TTS Ch {ch} part {part}/{total} ({'cache hit' if hit else 'synthesized'})"
        ),
    )

    # 6. Mix & Normalize MP3 + Write Script / Shownotes / Metadata
    rebuild_all_feeds(config.output_dir, config)  # ensures cover images exist
    cover_path = config.output_dir / f"cover-{topic}.png"
    audio_filename = "episode.mp3"
    output_mp3 = ep_dir / audio_filename

    _log(f"[{topic}] Mixing and normalizing audio (-16 LUFS) -> {output_mp3}...")
    total_dur, chapter_timestamps = mix_episode_audio(
        chapter_wavs=chapter_wavs,
        output_mp3=output_mp3,
        cover_path=cover_path,
        id3_meta={
            "title": outline.episode_title,
            "artist": config.feed.author,
            "album": track.title,
            "date": ep_date,
            "comment": outline.episode_summary,
        },
    )

    article_refs = [
        ArticleRef(id=item.id, title=item.title, url=item.url, source=item.source)
        for item in enriched_items
    ]
    metadata = EpisodeMetadata(
        topic=topic,
        date=ep_date,
        episode_title=outline.episode_title,
        episode_summary=outline.episode_summary,
        audio_filename=audio_filename,
        audio_size_bytes=output_mp3.stat().st_size,
        duration_seconds=total_dur,
        tts_engine=engine.engine_id,
        chapters=chapter_timestamps,
        articles=article_refs,
    )

    (ep_dir / "script.json").write_bytes(
        json.dumps(
            {
                "outline": outline.model_dump(mode="json"),
                "chapters": [c.model_dump(mode="json") for c in chapters],
            },
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")
    )
    (ep_dir / "script.md").write_text(render_script_markdown(outline, chapters, config), encoding="utf-8")
    (ep_dir / "shownotes.md").write_text(render_shownotes_markdown(metadata), encoding="utf-8")
    (ep_dir / "transcript.txt").write_text(render_youtube_transcript_txt(chapters), encoding="utf-8")
    (ep_dir / "transcript.vtt").write_text(
        render_webvtt(chapters, chapter_timestamps, config),
        encoding="utf-8",
    )
    (ep_dir / "script.html").write_text(
        render_script_html(metadata, chapters, config),
        encoding="utf-8",
    )
    (ep_dir / "metadata.json").write_text(metadata.model_dump_json(indent=2), encoding="utf-8")

    # 7. Mark used articles as broadcasted & rebuild RSS feeds
    history.mark_broadcasted(enriched_items, topic, ep_date)
    rebuild_all_feeds(config.output_dir, config)
    _log(f"[{topic}] Completed! Duration: {total_dur:.1f}s -> {output_mp3}")
    return metadata

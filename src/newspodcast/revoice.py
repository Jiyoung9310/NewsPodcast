"""Re-synthesize audio from an existing script.md without re-running LLM script generation."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from newspodcast.audio.mixer import mix_episode_audio
from newspodcast.config import AppConfig
from newspodcast.feed.github_publisher import (
    render_pages_index_html,
    upload_episode_to_release,
)
from newspodcast.feed.rss_builder import rebuild_all_feeds
from newspodcast.models import EpisodeMetadata, TopicType
from newspodcast.pipeline import build_tts_engine
from newspodcast.scriptwriter.generator import render_shownotes_markdown
from newspodcast.scriptwriter.parser import parse_script_markdown
from newspodcast.scriptwriter.transcript import (
    render_script_html,
    render_webvtt,
    render_youtube_transcript_txt,
)
from newspodcast.tts.base import TTSEngine

logger = logging.getLogger(__name__)


def revoice_from_script(
    topic: TopicType,
    episode_date: str,
    script_md_path: Path,
    metadata_path: Path,
    ep_dir: Path,
    output_dir: Path,
    cache_dir: Path,
    config: AppConfig,
    tts_mode: str = "gemini",
    max_chunk_chars: int = 1800,
    guid_suffix: str | None = "v2",
    tts_engine: TTSEngine | None = None,
    status_cb: Callable[[str], None] | None = None,
) -> EpisodeMetadata:
    """Re-synthesize MP3 and transcript artifacts from an existing script.md + metadata.json."""

    def _log(msg: str) -> None:
        logger.info(msg)
        if status_cb:
            status_cb(msg)

    ep_dir.mkdir(parents=True, exist_ok=True)
    md_text = script_md_path.read_text(encoding="utf-8")
    chapters = parse_script_markdown(md_text, config)
    if not chapters:
        raise ValueError(f"No chapters/dialogue turns found in {script_md_path}")

    existing_meta = EpisodeMetadata.model_validate_json(metadata_path.read_text(encoding="utf-8"))
    engine = tts_engine or build_tts_engine(tts_mode, config)
    chunks_dir = cache_dir / topic / f"{episode_date}-revoice" / "chunks"

    _log(
        f"[{topic}] Revoicing {len(chapters)} chapters from {script_md_path.name} "
        f"via {engine.engine_id} ({engine.model_id}, max_chunk_chars={max_chunk_chars})..."
    )
    chapter_wavs = engine.synthesize_chapters(
        chapters=chapters,
        chunks_dir=chunks_dir,
        max_chunk_chars=max_chunk_chars,
        on_chunk_done=lambda ch, part, total, hit: _log(
            f"[{topic}] TTS Ch {ch} part {part}/{total} ({'cache hit' if hit else 'synthesized'})"
        ),
    )

    rebuild_all_feeds(output_dir, config)
    cover_path = output_dir / f"cover-{topic}.png"
    audio_filename = "episode.mp3"
    output_mp3 = ep_dir / audio_filename

    _log(f"[{topic}] Mixing and normalizing revoiced audio (-16 LUFS) -> {output_mp3}...")
    total_dur, chapter_timestamps = mix_episode_audio(
        chapter_wavs=chapter_wavs,
        output_mp3=output_mp3,
        cover_path=cover_path,
        id3_meta={
            "title": existing_meta.episode_title,
            "artist": config.feed.author,
            "album": config.tracks[topic].title,
            "date": episode_date,
            "comment": existing_meta.episode_summary,
        },
    )

    updated_meta = existing_meta.model_copy(
        update={
            "audio_filename": audio_filename,
            "audio_size_bytes": output_mp3.stat().st_size,
            "duration_seconds": total_dur,
            "tts_engine": engine.engine_id,
            "guid_suffix": guid_suffix,
            "chapters": chapter_timestamps,
            "created_at": datetime.now(timezone.utc) if guid_suffix else existing_meta.created_at,
        }
    )

    if (ep_dir / "script.md").resolve() != script_md_path.resolve():
        (ep_dir / "script.md").write_text(md_text, encoding="utf-8")

    (ep_dir / "script.json").write_bytes(
        json.dumps(
            {
                "outline": {
                    "episode_title": updated_meta.episode_title,
                    "episode_summary": updated_meta.episode_summary,
                },
                "chapters": [c.model_dump(mode="json") for c in chapters],
            },
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")
    )
    (ep_dir / "shownotes.md").write_text(render_shownotes_markdown(updated_meta), encoding="utf-8")
    (ep_dir / "transcript.txt").write_text(render_youtube_transcript_txt(chapters), encoding="utf-8")
    (ep_dir / "transcript.vtt").write_text(
        render_webvtt(chapters, chapter_timestamps, config),
        encoding="utf-8",
    )
    (ep_dir / "script.html").write_text(
        render_script_html(updated_meta, chapters, config),
        encoding="utf-8",
    )
    (ep_dir / "metadata.json").write_text(updated_meta.model_dump_json(indent=2), encoding="utf-8")
    rebuild_all_feeds(output_dir, config)
    return updated_meta


def fetch_remote_episode_inputs(
    repo: str,
    topic: TopicType,
    episode_date: str,
    dest_dir: Path,
    overwrite: bool = True,
) -> tuple[Path, Path]:
    """Download {topic}-{date}-script.md from GitHub Release and metadata.json from gh-pages."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    script_path = dest_dir / "script.md"
    meta_path = dest_dir / "metadata.json"

    tag = f"ep-{topic}-{episode_date}"
    asset_name = f"{topic}-{episode_date}-script.md"
    if overwrite or not script_path.exists():
        subprocess.run(
            [
                "gh",
                "release",
                "download",
                tag,
                "--repo",
                repo,
                "--pattern",
                asset_name,
                "--output",
                str(script_path),
                "--clobber",
            ],
            check=True,
        )

    if overwrite or not meta_path.exists():
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir)
            subprocess.run(
                [
                    "git",
                    "clone",
                    "--depth",
                    "1",
                    "--branch",
                    "gh-pages",
                    f"https://github.com/{repo}.git",
                    str(tmp_root / "ghp"),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            remote_meta = tmp_root / "ghp" / "state" / "episodes" / topic / episode_date / "metadata.json"
            if not remote_meta.exists():
                raise FileNotFoundError(f"metadata.json not found on gh-pages: {remote_meta}")
            shutil.copy2(remote_meta, meta_path)

    return script_path, meta_path


def publish_revoiced_to_github_pages(
    repo: str,
    pages_url: str,
    topic: TopicType,
    episode_date: str,
    ep_dir: Path,
    config: AppConfig,
    owner_email: str | None = None,
    dry_run: bool = False,
) -> list[Path]:
    """Upload revoiced MP3 to GitHub Release and update gh-pages while preserving all prior episodes."""
    clean_pages_url = pages_url.rstrip("/")
    meta_path = ep_dir / "metadata.json"
    meta = EpisodeMetadata.model_validate_json(meta_path.read_text(encoding="utf-8"))

    release_url = upload_episode_to_release(repo, ep_dir, meta, dry_run=dry_run)
    ep_pages_base = f"{clean_pages_url}/episodes/{topic}/{episode_date}"

    meta.audio_url = release_url
    meta.script_url = f"{ep_pages_base}/script.html"
    meta.transcript_vtt_url = f"{ep_pages_base}/transcript.vtt"
    meta.transcript_txt_url = f"{ep_pages_base}/transcript.txt"

    chapters = parse_script_markdown((ep_dir / "script.md").read_text(encoding="utf-8"), config)
    (ep_dir / "script.html").write_text(render_script_html(meta, chapters, config), encoding="utf-8")
    meta_path.write_text(meta.model_dump_json(indent=2), encoding="utf-8")

    with tempfile.TemporaryDirectory() as tmp_dir:
        stage_dir = Path(tmp_dir) / "ghp"
        subprocess.run(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "--branch",
                "gh-pages",
                f"https://github.com/{repo}.git",
                str(stage_dir),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        # Build a temporary output view combining all existing episodes from gh-pages + our updated one
        combined_out = Path(tmp_dir) / "combined_out"
        combined_out.mkdir(parents=True, exist_ok=True)
        state_episodes = stage_dir / "state" / "episodes"
        if state_episodes.exists():
            shutil.copytree(state_episodes, combined_out / "episodes", dirs_exist_ok=True)

        target_ep_out = combined_out / "episodes" / topic / episode_date
        target_ep_out.mkdir(parents=True, exist_ok=True)
        shutil.copy2(meta_path, target_ep_out / "metadata.json")

        feeds = rebuild_all_feeds(
            combined_out,
            config,
            base_url_override=clean_pages_url,
            owner_email_override=owner_email,
        )

        # Copy updated RSS feeds, covers, index.html, state metadata, and web transcripts into gh-pages stage
        for fname in ("feed-android.xml", "feed-ai-tech.xml", "feed.xml", "cover-android.png", "cover-ai-tech.png", "cover-all.png"):
            shutil.copy2(combined_out / fname, stage_dir / fname)

        (stage_dir / "index.html").write_text(
            render_pages_index_html(combined_out, clean_pages_url, config),
            encoding="utf-8",
        )
        (stage_dir / ".nojekyll").write_text("", encoding="utf-8")

        stage_meta_dir = stage_dir / "state" / "episodes" / topic / episode_date
        stage_meta_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(meta_path, stage_meta_dir / "metadata.json")

        stage_web_dir = stage_dir / "episodes" / topic / episode_date
        stage_web_dir.mkdir(parents=True, exist_ok=True)
        for fname in ("script.html", "transcript.vtt", "transcript.txt"):
            src = ep_dir / fname
            if src.exists():
                shutil.copy2(src, stage_web_dir / fname)

        if not dry_run:
            subprocess.run(["git", "-C", str(stage_dir), "add", "-A"], check=True)
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(stage_dir),
                    "commit",
                    "-m",
                    f"chore(podcast): revoice {topic} {episode_date} ({meta.guid_suffix or 'v1'})",
                ],
                check=True,
            )
            subprocess.run(
                ["git", "-C", str(stage_dir), "push", "origin", "gh-pages"],
                check=True,
            )

        return feeds

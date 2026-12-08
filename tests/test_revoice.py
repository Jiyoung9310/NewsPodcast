"""Tests for markdown script parsing, revoice pipeline, and v2 GUID RSS output."""

from __future__ import annotations

import io
import math
import struct
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

from newspodcast.config import load_config
from newspodcast.feed.github_publisher import build_release_asset_url, publish_to_github
from newspodcast.models import ArticleRef, ChapterTimestamp, DialogueTurn, EpisodeMetadata
from newspodcast.revoice import revoice_from_script
from newspodcast.scriptwriter.parser import parse_script_markdown
from newspodcast.tts.base import TTSEngine


class _FakeToneTTS(TTSEngine):
    def __init__(self) -> None:
        self.engine_id = "gemini"
        self.model_id = "gemini-3.8-flash-tts"
        self.voices = ("en-us-jori", "en-us-mako")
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


def test_parse_script_markdown_extracts_chapters_and_turns() -> None:
    cfg = load_config(root_dir=Path("/Users/jiyoung/workspace/NewsPotcast"))
    md = """# 테스트 제목

> 요약 문장
- 총 대본 길이: 100자

## 1. 오프닝 & 헤드라인

**민지**: 민지: 안녕하세요! 오늘 안드로이드 소식이에요.

**준호**: 네, Kotlin 2.5 소식부터 볼까요?

## 2. 딥다이브

**민지**: 컴포즈 성능이 정말 좋아졌네요.
"""
    chapters = parse_script_markdown(md, cfg)
    assert len(chapters) == 2
    assert chapters[0].chapter_index == 1
    assert chapters[0].title == "오프닝 & 헤드라인"
    assert len(chapters[0].turns) == 2
    assert chapters[0].turns[0].speaker == "host"
    assert chapters[0].turns[0].text == "안녕하세요! 오늘 안드로이드 소식이에요."
    assert chapters[0].turns[1].speaker == "expert"
    assert chapters[1].chapter_index == 2
    assert len(chapters[1].turns) == 1


def test_revoice_from_script_updates_v2_guid_and_release_asset_name(tmp_path: Path) -> None:
    cfg = load_config(root_dir=Path("/Users/jiyoung/workspace/NewsPotcast"))
    cfg.output_dir = tmp_path / "output"
    cfg.cache_dir = tmp_path / "cache"

    ep_dir = cfg.output_dir / "episodes" / "android" / "2026-12-05"
    ep_dir.mkdir(parents=True)

    script_md = ep_dir / "script.md"
    script_md.write_text(
        "# 안드로이드 테스트\n\n"
        "## 1. 오프닝\n\n"
        "**민지**: 안녕하세요 반갑습니다.\n\n"
        "**준호**: 네 오늘 소식 전해드릴게요.\n\n"
        "## 2. 본론\n\n"
        "**민지**: 안드로이드 18 소식이네요.\n",
        encoding="utf-8",
    )

    orig_meta = EpisodeMetadata(
        topic="android",
        date="2026-12-05",
        episode_title="안드로이드 18과 Kotlin 2.5",
        episode_summary="요약입니다.",
        audio_filename="episode.mp3",
        audio_size_bytes=1234,
        duration_seconds=100.0,
        tts_engine="edge",
        chapters=[
            ChapterTimestamp(chapter_index=1, title="오프닝", start_seconds=2.0, duration_seconds=40.0),
        ],
        articles=[
            ArticleRef(id="a1", title="Android 18", url="https://developer.android.com", source="Android Blog")
        ],
    )
    meta_path = ep_dir / "metadata.json"
    meta_path.write_text(orig_meta.model_dump_json(indent=2), encoding="utf-8")

    fake_tts = _FakeToneTTS()
    updated = revoice_from_script(
        topic="android",
        episode_date="2026-12-05",
        script_md_path=script_md,
        metadata_path=meta_path,
        ep_dir=ep_dir,
        output_dir=cfg.output_dir,
        cache_dir=cfg.cache_dir,
        config=cfg,
        max_chunk_chars=1800,
        guid_suffix="v2",
        tts_engine=fake_tts,
    )

    assert updated.tts_engine == "gemini"
    assert updated.guid_suffix == "v2"
    assert fake_tts.calls == 2
    assert (ep_dir / "episode.mp3").exists()
    assert (ep_dir / "transcript.txt").exists()
    assert (ep_dir / "transcript.vtt").exists()
    assert (ep_dir / "script.html").exists()

    def fake_upload(repo: str, ep_dir_arg: Path, meta_arg: EpisodeMetadata, dry_run: bool) -> str:
        tag = f"ep-{meta_arg.topic}-{meta_arg.date}"
        asset = f"{meta_arg.topic}-{meta_arg.date}-{meta_arg.guid_suffix}.mp3"
        return build_release_asset_url(repo, tag, asset)

    publish_to_github(
        output_dir=cfg.output_dir,
        config=cfg,
        repo="Jiyoung9310/NewsPotcast",
        pages_url="https://Jiyoung9310.github.io/NewsPotcast",
        episode_date="2026-12-05",
        topics=["android"],
        owner_email="ji9310@gmail.com",
        upload_fn=fake_upload,
    )

    root = ET.fromstring((cfg.output_dir / "feed-android.xml").read_text(encoding="utf-8"))
    item = root.find("./channel/item")
    assert item is not None
    guid = item.find("guid")
    assert guid is not None
    assert guid.text == "android-2026-12-05-v2"
    enclosure = item.find("enclosure")
    assert enclosure is not None
    assert enclosure.attrib["url"].endswith("/ep-android-2026-12-05/android-2026-12-05-v2.mp3")

"""Tests for GitHub Releases/Pages publisher, YouTube RSS requirements, and workflow YAML."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

from newspodcast.config import load_config
from newspodcast.feed.github_publisher import build_release_asset_url, publish_to_github
from newspodcast.models import ArticleRef, ChapterScript, ChapterTimestamp, DialogueTurn, EpisodeMetadata
from newspodcast.scriptwriter.transcript import (
    render_script_html,
    render_webvtt,
    render_youtube_transcript_txt,
)

ATOM_NS = "http://www.w3.org/2005/Atom"
ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
PODCAST_NS = "https://podcastindex.org/namespace/1.0"


def test_publish_to_github_sets_release_url_and_youtube_rss_fields(tmp_path: Path) -> None:
    cfg = load_config(root_dir=Path(__file__).resolve().parents[1])
    cfg.output_dir = tmp_path / "output"
    ep_dir = cfg.output_dir / "episodes" / "android" / "2026-12-05"
    ep_dir.mkdir(parents=True)

    mp3_path = ep_dir / "episode.mp3"
    mp3_path.write_bytes(b"FAKE_MP3_DATA" * 100)

    meta = EpisodeMetadata(
        topic="android",
        date="2026-12-05",
        episode_title="안드로이드 18과 Kotlin 2.5",
        episode_summary="핵심 요약입니다.",
        audio_filename="episode.mp3",
        audio_size_bytes=mp3_path.stat().st_size,
        duration_seconds=900.0,
        tts_engine="edge",
        chapters=[
            ChapterTimestamp(chapter_index=1, title="오프닝", start_seconds=2.0, duration_seconds=60.0),
            ChapterTimestamp(chapter_index=2, title="컴포즈 딥다이브", start_seconds=64.0, duration_seconds=300.0),
        ],
        articles=[
            ArticleRef(
                id="a1",
                title="Android 18 Beta",
                url="https://developer.android.com/18",
                source="Android Developers Blog",
            )
        ],
    )
    (ep_dir / "metadata.json").write_text(meta.model_dump_json(indent=2), encoding="utf-8")

    chapters = [
        ChapterScript(
            chapter_index=1,
            title="오프닝",
            turns=[
                DialogueTurn(speaker="host", text="안녕하세요! |반가워요| Android 18 소식이에요.", style="casual"),
            ],
        ),
        ChapterScript(
            chapter_index=2,
            title="컴포즈 딥다이브",
            turns=[
                DialogueTurn(speaker="expert", text="컴포즈 성능이 엄청 좋아졌습니다 <laugh>.", style="casual"),
            ],
        ),
    ]
    (ep_dir / "script.json").write_text(
        json.dumps({"chapters": [c.model_dump(mode="json") for c in chapters]}, ensure_ascii=False),
        encoding="utf-8",
    )
    (ep_dir / "transcript.txt").write_text(render_youtube_transcript_txt(chapters), encoding="utf-8")
    (ep_dir / "transcript.vtt").write_text(render_webvtt(chapters, meta.chapters, cfg), encoding="utf-8")
    (ep_dir / "script.html").write_text(render_script_html(meta, chapters, cfg), encoding="utf-8")

    uploaded_calls: list[tuple[str, str]] = []

    def fake_upload(repo: str, ep_dir_arg: Path, meta_arg: EpisodeMetadata, dry_run: bool) -> str:
        tag = f"ep-{meta_arg.topic}-{meta_arg.date}"
        asset = f"{meta_arg.topic}-{meta_arg.date}.mp3"
        uploaded_calls.append((repo, tag))
        return build_release_asset_url(repo, tag, asset)

    feeds = publish_to_github(
        output_dir=cfg.output_dir,
        config=cfg,
        repo="jiyoung/NewsPodcast",
        pages_url="https://jiyoung.github.io/NewsPodcast",
        episode_date="2026-12-05",
        topics=["android", "ai-tech"],
        owner_email="owner@example.com",
        upload_fn=fake_upload,
    )

    assert len(feeds) == 3
    assert uploaded_calls == [("jiyoung/NewsPodcast", "ep-android-2026-12-05")]

    updated_meta = EpisodeMetadata.model_validate_json((ep_dir / "metadata.json").read_text(encoding="utf-8"))
    expected_url = "https://github.com/jiyoung/NewsPodcast/releases/download/ep-android-2026-12-05/android-2026-12-05.mp3"
    assert updated_meta.audio_url == expected_url
    assert updated_meta.script_url == "https://jiyoung.github.io/NewsPodcast/episodes/android/2026-12-05/script.html"
    assert updated_meta.transcript_vtt_url == "https://jiyoung.github.io/NewsPodcast/episodes/android/2026-12-05/transcript.vtt"
    assert updated_meta.transcript_txt_url == "https://jiyoung.github.io/NewsPodcast/episodes/android/2026-12-05/transcript.txt"

    # script.html should be re-rendered with the GitHub Release MP3 URL
    script_html = (ep_dir / "script.html").read_text(encoding="utf-8")
    assert expected_url in script_html
    assert 'class="reaction">반가워요</span>' in script_html

    assert (cfg.output_dir / ".nojekyll").exists()
    index_html = (cfg.output_dir / "index.html").read_text(encoding="utf-8")
    assert "https://jiyoung.github.io/NewsPodcast/feed-android.xml" in index_html
    assert "대본 보기" in index_html

    root = ET.fromstring((cfg.output_dir / "feed-android.xml").read_text(encoding="utf-8"))
    channel = root.find("channel")
    assert channel is not None

    atom_link = channel.find(f"{{{ATOM_NS}}}link")
    assert atom_link is not None
    assert atom_link.attrib["rel"] == "self"
    assert atom_link.attrib["href"] == "https://jiyoung.github.io/NewsPodcast/feed-android.xml"

    owner_email_el = channel.find(f"{{{ITUNES_NS}}}owner/{{{ITUNES_NS}}}email")
    assert owner_email_el is not None
    assert owner_email_el.text == "owner@example.com"

    item = channel.find("item")
    assert item is not None
    enclosure = item.find("enclosure")
    assert enclosure is not None
    assert enclosure.attrib["url"] == expected_url

    desc = item.find("description")
    assert desc is not None and desc.text is not None
    assert "📄 전체 대본 보기: https://jiyoung.github.io/NewsPodcast/episodes/android/2026-12-05/script.html" in desc.text
    assert "00:00 인트로" in desc.text
    assert "01:04 2. 컴포즈 딥다이브" in desc.text

    transcript_el = item.find(f"{{{PODCAST_NS}}}transcript")
    assert transcript_el is not None
    assert transcript_el.attrib["url"] == "https://jiyoung.github.io/NewsPodcast/episodes/android/2026-12-05/transcript.vtt"
    assert transcript_el.attrib["type"] == "text/vtt"


def test_transcript_renderers_produce_clean_txt_and_valid_vtt() -> None:
    cfg = load_config(root_dir=Path(__file__).resolve().parents[1])
    chapters = [
        ChapterScript(
            chapter_index=1,
            title="오프닝",
            turns=[
                DialogueTurn(speaker="host", text="오늘 안드로이드 소식 볼게요 |네 좋아요| <laugh>"),
                DialogueTurn(speaker="expert", text="Kotlin 2.5가 나왔어요."),
            ],
        )
    ]
    timestamps = [ChapterTimestamp(chapter_index=1, title="오프닝", start_seconds=2.0, duration_seconds=20.0)]

    txt = render_youtube_transcript_txt(chapters)
    assert "|" not in txt
    assert "<laugh>" not in txt
    assert "오늘 안드로이드 소식 볼게요\nKotlin 2.5가 나왔어요." in txt

    vtt = render_webvtt(chapters, timestamps, cfg)
    assert vtt.startswith("WEBVTT")
    assert "00:00:02.000 -->" in vtt
    assert "--> 00:00:22.000" in vtt
    assert "민지: 오늘 안드로이드 소식 볼게요" in vtt
    assert "준호: Kotlin 2.5가 나왔어요." in vtt


def test_github_actions_workflow_yaml_valid() -> None:
    wf_path = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "daily-podcast.yml"
    assert wf_path.exists()
    parsed = yaml.safe_load(wf_path.read_text(encoding="utf-8"))

    # Note: YAML 1.1 parses top-level 'on:' key as boolean True unless quoted
    on_block = parsed.get("on") if "on" in parsed else parsed.get(True)
    assert on_block is not None
    assert "schedule" not in on_block
    assert "workflow_dispatch" in on_block
    assert on_block["workflow_dispatch"]["inputs"]["tts"]["default"] == "gemini"
    assert parsed["permissions"]["contents"] == "write"
    steps_text = "\n".join(str(s.get("run", "")) for s in parsed["jobs"]["generate-and-publish"]["steps"])
    assert "TZ=Asia/Seoul" in steps_text
    assert "publish-github" in steps_text
    assert "script.html" in steps_text
    assert "transcript.vtt" in steps_text

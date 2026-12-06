"""Tests for GitHub Releases/Pages publisher, YouTube RSS requirements, and workflow YAML."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

from newspodcast.config import load_config
from newspodcast.feed.github_publisher import build_release_asset_url, publish_to_github
from newspodcast.models import ArticleRef, ChapterTimestamp, EpisodeMetadata

ATOM_NS = "http://www.w3.org/2005/Atom"
ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"


def test_publish_to_github_sets_release_url_and_youtube_rss_fields(tmp_path: Path) -> None:
    cfg = load_config(root_dir=Path("/Users/jiyoung/workspace/NewsPotcast"))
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

    uploaded_calls: list[tuple[str, str]] = []

    def fake_upload(repo: str, ep_dir_arg: Path, meta_arg: EpisodeMetadata, dry_run: bool) -> str:
        tag = f"ep-{meta_arg.topic}-{meta_arg.date}"
        asset = f"{meta_arg.topic}-{meta_arg.date}.mp3"
        uploaded_calls.append((repo, tag))
        return build_release_asset_url(repo, tag, asset)

    feeds = publish_to_github(
        output_dir=cfg.output_dir,
        config=cfg,
        repo="jiyoung/NewsPotcast",
        pages_url="https://jiyoung.github.io/NewsPotcast",
        episode_date="2026-12-05",
        topics=["android", "ai-tech"],
        owner_email="owner@example.com",
        upload_fn=fake_upload,
    )

    assert len(feeds) == 3
    assert uploaded_calls == [("jiyoung/NewsPotcast", "ep-android-2026-12-05")]

    updated_meta = EpisodeMetadata.model_validate_json((ep_dir / "metadata.json").read_text(encoding="utf-8"))
    expected_url = "https://github.com/jiyoung/NewsPotcast/releases/download/ep-android-2026-12-05/android-2026-12-05.mp3"
    assert updated_meta.audio_url == expected_url

    assert (cfg.output_dir / ".nojekyll").exists()
    index_html = (cfg.output_dir / "index.html").read_text(encoding="utf-8")
    assert "https://jiyoung.github.io/NewsPotcast/feed-android.xml" in index_html

    root = ET.fromstring((cfg.output_dir / "feed-android.xml").read_text(encoding="utf-8"))
    channel = root.find("channel")
    assert channel is not None

    atom_link = channel.find(f"{{{ATOM_NS}}}link")
    assert atom_link is not None
    assert atom_link.attrib["rel"] == "self"
    assert atom_link.attrib["href"] == "https://jiyoung.github.io/NewsPotcast/feed-android.xml"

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
    assert "00:00 인트로" in desc.text
    assert "01:04 2. 컴포즈 딥다이브" in desc.text


def test_github_actions_workflow_yaml_valid() -> None:
    wf_path = Path("/Users/jiyoung/workspace/NewsPotcast/.github/workflows/daily-podcast.yml")
    assert wf_path.exists()
    parsed = yaml.safe_load(wf_path.read_text(encoding="utf-8"))

    # Note: YAML 1.1 parses top-level 'on:' key as boolean True unless quoted
    on_block = parsed.get("on") if "on" in parsed else parsed.get(True)
    assert on_block is not None
    assert on_block["schedule"][0]["cron"] == "0 20 * * *"
    assert on_block["workflow_dispatch"]["inputs"]["tts"]["default"] == "gemini"
    assert parsed["permissions"]["contents"] == "write"
    steps_text = "\n".join(str(s.get("run", "")) for s in parsed["jobs"]["generate-and-publish"]["steps"])
    assert "TZ=Asia/Seoul" in steps_text
    assert "publish-github" in steps_text

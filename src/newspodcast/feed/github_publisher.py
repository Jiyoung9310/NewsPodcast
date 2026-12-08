"""GitHub Releases MP3 uploader and GitHub Pages RSS publisher for YouTube Podcasts."""

from __future__ import annotations

import html
import json
import logging
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from newspodcast.audio.duration import format_timestamp
from newspodcast.config import AppConfig
from newspodcast.feed.rss_builder import _load_episodes, rebuild_all_feeds
from newspodcast.models import ChapterScript, EpisodeMetadata, TopicType
from newspodcast.scriptwriter.transcript import render_script_html

logger = logging.getLogger(__name__)


def build_release_asset_url(repo: str, tag: str, asset_name: str) -> str:
    return f"https://github.com/{repo}/releases/download/{tag}/{asset_name}"


def upload_episode_to_release(
    repo: str,
    ep_dir: Path,
    meta: EpisodeMetadata,
    dry_run: bool = False,
) -> str:
    """Upload episode MP3 (+ shownotes/script) to a GitHub Release via gh CLI and return public MP3 URL."""
    tag = f"ep-{meta.topic}-{meta.date}"
    asset_name = (
        f"{meta.topic}-{meta.date}-{meta.guid_suffix}.mp3"
        if meta.guid_suffix
        else f"{meta.topic}-{meta.date}.mp3"
    )
    asset_url = build_release_asset_url(repo, tag, asset_name)

    if dry_run:
        logger.info("[dry-run] Would upload %s to release %s (%s)", ep_dir / meta.audio_filename, tag, asset_url)
        return asset_url

    mp3_src = ep_dir / meta.audio_filename
    if not mp3_src.exists():
        raise FileNotFoundError(f"Episode MP3 not found: {mp3_src}")

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        staged_mp3 = tmp_root / asset_name
        shutil.copy2(mp3_src, staged_mp3)
        upload_files = [str(staged_mp3)]

        shownotes_src = ep_dir / "shownotes.md"
        notes_file = tmp_root / f"{meta.topic}-{meta.date}-shownotes.md"
        if shownotes_src.exists():
            shutil.copy2(shownotes_src, notes_file)
            upload_files.append(str(notes_file))
        else:
            notes_file.write_text(meta.episode_summary, encoding="utf-8")

        script_src = ep_dir / "script.md"
        if script_src.exists():
            staged_script = tmp_root / f"{meta.topic}-{meta.date}-script.md"
            shutil.copy2(script_src, staged_script)
            upload_files.append(str(staged_script))

        for extra_name in ("transcript.txt", "transcript.vtt"):
            extra_src = ep_dir / extra_name
            if extra_src.exists():
                staged_extra = tmp_root / f"{meta.topic}-{meta.date}-{extra_name}"
                shutil.copy2(extra_src, staged_extra)
                upload_files.append(str(staged_extra))

        check_proc = subprocess.run(
            ["gh", "release", "view", tag, "--repo", repo],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if check_proc.returncode == 0:
            subprocess.run(
                ["gh", "release", "upload", tag, *upload_files, "--repo", repo, "--clobber"],
                check=True,
            )
        else:
            subprocess.run(
                [
                    "gh",
                    "release",
                    "create",
                    tag,
                    *upload_files,
                    "--repo",
                    repo,
                    "--title",
                    f"[{meta.date}] {meta.episode_title}",
                    "--notes-file",
                    str(notes_file),
                ],
                check=True,
            )

    return asset_url


def render_pages_index_html(output_dir: Path, pages_url: str, config: AppConfig) -> str:
    """Render a clean static landing page for GitHub Pages listing RSS URLs and recent episodes."""
    clean_base = pages_url.rstrip("/")
    episodes = _load_episodes(output_dir, ["android", "ai-tech"])[:20]

    ep_items = []
    for ep in episodes:
        audio_href = html.escape(ep.audio_url or f"{clean_base}/episodes/{ep.topic}/{ep.date}/{ep.audio_filename}", quote=True)
        script_link = (
            f' · <a href="{html.escape(ep.script_url, quote=True)}">대본 보기</a>'
            if ep.script_url
            else ""
        )
        ep_items.append(
            f"<li><strong>[{html.escape(ep.topic)}] {html.escape(ep.date)}</strong> — "
            f"{html.escape(ep.episode_title)} ({format_timestamp(ep.duration_seconds)}) "
            f'— <a href="{audio_href}">MP3</a>{script_link}</li>'
        )
    ep_list_html = "\n".join(ep_items) if ep_items else "<li>아직 발행된 에피소드가 없습니다.</li>"

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(config.feed.combined_title)}</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; max-width: 760px; margin: 2rem auto; padding: 0 1rem; line-height: 1.6; color: #1f2937; }}
    code {{ background: #f3f4f6; padding: 0.15rem 0.4rem; border-radius: 4px; }}
    .card {{ border: 1px solid #e5e7eb; border-radius: 10px; padding: 1rem 1.25rem; margin-bottom: 1rem; }}
  </style>
</head>
<body>
  <h1>{html.escape(config.feed.combined_title)}</h1>
  <p>{html.escape(config.feed.combined_description)}</p>
  <div class="card">
    <h2>RSS 구독 피드 (YouTube Studio / 팟캐스트 앱 등록용)</h2>
    <ul>
      <li><strong>Android 데일리 브리프</strong>: <a href="{clean_base}/feed-android.xml"><code>{clean_base}/feed-android.xml</code></a></li>
      <li><strong>AI·테크 데일리 딥다이브</strong>: <a href="{clean_base}/feed-ai-tech.xml"><code>{clean_base}/feed-ai-tech.xml</code></a></li>
      <li><strong>전체 통합 피드</strong>: <a href="{clean_base}/feed.xml"><code>{clean_base}/feed.xml</code></a></li>
    </ul>
  </div>
  <h2>최근 에피소드</h2>
  <ul>
    {ep_list_html}
  </ul>
</body>
</html>
"""


def publish_to_github(
    output_dir: Path,
    config: AppConfig,
    repo: str,
    pages_url: str,
    episode_date: str,
    topics: list[TopicType],
    owner_email: str | None = None,
    dry_run: bool = False,
    upload_fn: Callable[[str, Path, EpisodeMetadata, bool], str] | None = None,
) -> list[Path]:
    """Upload generated episodes to GitHub Releases, update metadata.json audio_url, and rebuild Pages RSS."""
    uploader = upload_fn or upload_episode_to_release
    clean_pages_url = pages_url.rstrip("/")

    for topic in topics:
        ep_dir = output_dir / "episodes" / topic / episode_date
        meta_path = ep_dir / "metadata.json"
        mp3_path = ep_dir / "episode.mp3"
        if not meta_path.exists() or not mp3_path.exists():
            logger.info("[%s] No episode artifacts for %s; skipping release upload.", topic, episode_date)
            continue

        meta = EpisodeMetadata.model_validate_json(meta_path.read_text(encoding="utf-8"))
        release_url = uploader(repo, ep_dir, meta, dry_run)
        meta.audio_url = release_url

        ep_pages_base = f"{clean_pages_url}/episodes/{topic}/{episode_date}"
        script_json_path = ep_dir / "script.json"
        if (ep_dir / "script.html").exists() or script_json_path.exists():
            meta.script_url = f"{ep_pages_base}/script.html"
        if (ep_dir / "transcript.vtt").exists():
            meta.transcript_vtt_url = f"{ep_pages_base}/transcript.vtt"
        if (ep_dir / "transcript.txt").exists():
            meta.transcript_txt_url = f"{ep_pages_base}/transcript.txt"

        if script_json_path.exists():
            try:
                raw_script = json.loads(script_json_path.read_text(encoding="utf-8"))
                chapters = [ChapterScript.model_validate(c) for c in raw_script.get("chapters", [])]
                (ep_dir / "script.html").write_text(
                    render_script_html(meta, chapters, config),
                    encoding="utf-8",
                )
            except Exception as exc:
                logger.warning("Failed to re-render script.html for %s/%s: %s", topic, episode_date, exc)

        meta_path.write_text(meta.model_dump_json(indent=2), encoding="utf-8")

    feeds = rebuild_all_feeds(
        output_dir,
        config,
        base_url_override=clean_pages_url,
        owner_email_override=owner_email,
    )
    (output_dir / "index.html").write_text(
        render_pages_index_html(output_dir, clean_pages_url, config),
        encoding="utf-8",
    )
    (output_dir / ".nojekyll").write_text("", encoding="utf-8")
    return feeds

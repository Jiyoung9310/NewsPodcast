"""Typer CLI for collecting news, generating dual-track podcasts, serving RSS, and scheduling."""

from __future__ import annotations

import asyncio
import logging
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional

import typer
from rich.console import Console
from rich.table import Table

from newspodcast.audio.duration import format_timestamp
from newspodcast.config import load_config
from newspodcast.feed.github_publisher import publish_to_github
from newspodcast.feed.rss_builder import rebuild_all_feeds
from newspodcast.feed.server import create_range_server, detect_lan_ip
from newspodcast.models import TopicType
from newspodcast.pipeline import collect_candidates_by_topic, run_topic_pipeline
from newspodcast.revoice import (
    fetch_remote_episode_inputs,
    publish_revoiced_to_github_pages,
    revoice_from_script,
)

app = typer.Typer(
    name="newspodcast",
    help="Android & AI/Tech Dual-Track Daily Korean Podcast Generator",
    no_args_is_help=True,
)
console = Console()


def _resolve_topics(topic: Literal["all", "android", "ai-tech"]) -> list[TopicType]:
    if topic == "all":
        return ["android", "ai-tech"]
    return [topic]


@app.command()
def collect(
    topic: Literal["all", "android", "ai-tech"] = typer.Option("all", help="Track to collect/preview"),
    hours: Optional[int] = typer.Option(None, help="Override lookback hours"),
    include_seen: bool = typer.Option(False, help="Include articles already broadcasted"),
    config_path: Optional[Path] = typer.Option(None, "--config", help="Path to config.yaml"),
) -> None:
    """Collect recent news and preview Android vs AI-Tech routing & priority scores."""
    cfg = load_config(config_path)
    buckets = asyncio.run(
        collect_candidates_by_topic(
            cfg,
            android_hours=hours,
            ai_hours=hours,
            filter_history=not include_seen,
        )
    )

    for t in _resolve_topics(topic):
        items = buckets[t]
        track = cfg.tracks[t]
        table = Table(title=f"{track.title} ({t}) — {len(items)} candidates (min: {track.min_articles})")
        table.add_column("#", justify="right", style="cyan")
        table.add_column("Score", justify="right", style="green")
        table.add_column("Source", style="magenta")
        table.add_column("Published (UTC)", style="dim")
        table.add_column("Title")

        for idx, item in enumerate(items[:25], start=1):
            src = item.source + (f" (+{len(item.also_seen_on)})" if item.also_seen_on else "")
            table.add_row(
                str(idx),
                f"{item.priority_score:.2f}",
                src,
                item.published_at.strftime("%m-%d %H:%M"),
                item.title[:80],
            )
        console.print(table)
        if len(items) < track.min_articles:
            console.print(
                f"[yellow]Notice:[/yellow] '{t}' has {len(items)} unseen items (< min_articles={track.min_articles}). "
                "Automatic generation will skip until more items accumulate (use --force to override)."
            )


@app.command()
def generate(
    topic: Literal["all", "android", "ai-tech"] = typer.Option("all", help="Which podcast track to generate"),
    date: Optional[str] = typer.Option(None, help="Episode date YYYY-MM-DD (default: today)"),
    hours: Optional[int] = typer.Option(None, help="Override lookback hours"),
    target_minutes: Optional[int] = typer.Option(None, help="Override target duration in minutes"),
    tts: Optional[Literal["gemini", "gemini-lite", "edge"]] = typer.Option(None, help="TTS engine"),
    resume: bool = typer.Option(False, help="Resume from cached checkpoints"),
    force: bool = typer.Option(False, help="Generate even if unseen articles < min_articles"),
    config_path: Optional[Path] = typer.Option(None, "--config", help="Path to config.yaml"),
) -> None:
    """Generate podcast MP3, script, shownotes, and update RSS feeds."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    cfg = load_config(config_path)
    ep_date = date or datetime.now().strftime("%Y-%m-%d")
    topics = _resolve_topics(topic)

    # Collect once upfront so both tracks share one network pass
    buckets = asyncio.run(
        collect_candidates_by_topic(
            cfg,
            android_hours=hours if "android" in topics else None,
            ai_hours=hours if "ai-tech" in topics else None,
            filter_history=True,
        )
    )

    for t in topics:
        console.print(f"\n[bold cyan]=== Generating track: {t} ({ep_date}) ===[/bold cyan]")
        meta = run_topic_pipeline(
            topic=t,
            config=cfg,
            episode_date=ep_date,
            tts_mode=tts,
            target_minutes=target_minutes,
            hours_override=hours,
            resume=resume,
            force=force,
            prefetched_candidates=buckets[t],
            status_cb=lambda m: console.print(f"  {m}"),
        )
        if meta:
            console.print(
                f"[bold green]Done ({t}):[/bold green] {meta.episode_title} "
                f"({format_timestamp(meta.duration_seconds)})"
            )
        else:
            console.print(f"[yellow]Skipped ({t})[/yellow]")


@app.command("rebuild-rss")
def rebuild_rss(
    base_url: Optional[str] = typer.Option(None, help="Override base URL for enclosures"),
    owner_email: Optional[str] = typer.Option(None, help="Override <itunes:email> for YouTube RSS verification"),
    config_path: Optional[Path] = typer.Option(None, "--config", help="Path to config.yaml"),
) -> None:
    """Rebuild feed-android.xml, feed-ai-tech.xml, and feed.xml from existing episodes."""
    cfg = load_config(config_path)
    feeds = rebuild_all_feeds(
        cfg.output_dir,
        cfg,
        base_url_override=base_url,
        owner_email_override=owner_email,
    )
    for f in feeds:
        console.print(f"[green]Updated:[/green] {f}")


@app.command("publish-github")
def publish_github(
    repo: str = typer.Option(..., help="GitHub repository (OWNER/REPO)"),
    pages_url: str = typer.Option(..., help="GitHub Pages base URL (e.g. https://user.github.io/NewsPotcast)"),
    date: Optional[str] = typer.Option(None, help="Episode date YYYY-MM-DD (default: today)"),
    topic: Literal["all", "android", "ai-tech"] = typer.Option("all", help="Track to publish"),
    owner_email: Optional[str] = typer.Option(None, help="Owner email for <itunes:email>"),
    dry_run: bool = typer.Option(False, help="Build RSS/index without calling gh release upload"),
    config_path: Optional[Path] = typer.Option(None, "--config", help="Path to config.yaml"),
) -> None:
    """Upload MP3s to GitHub Releases and rebuild GitHub Pages RSS feeds for YouTube."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    cfg = load_config(config_path)
    ep_date = date or datetime.now().strftime("%Y-%m-%d")
    feeds = publish_to_github(
        output_dir=cfg.output_dir,
        config=cfg,
        repo=repo,
        pages_url=pages_url,
        episode_date=ep_date,
        topics=_resolve_topics(topic),
        owner_email=owner_email,
        dry_run=dry_run,
    )
    for f in feeds:
        console.print(f"[green]Published feed:[/green] {f}")


@app.command()
def revoice(
    topic: Literal["android", "ai-tech"] = typer.Option(..., help="Track to revoice"),
    date: str = typer.Option(..., help="Episode date YYYY-MM-DD"),
    tts: Literal["gemini", "gemini-lite", "edge"] = typer.Option("gemini", help="TTS engine"),
    max_chunk_chars: int = typer.Option(1800, help="Max chars per TTS chunk (higher saves daily calls)"),
    guid_suffix: Optional[str] = typer.Option("v2", help="GUID suffix so YouTube/apps ingest as new episode"),
    publish_repo: Optional[str] = typer.Option(None, help="GitHub repo (OWNER/REPO) to download script & publish"),
    pages_url: Optional[str] = typer.Option(None, help="GitHub Pages base URL when publishing"),
    owner_email: Optional[str] = typer.Option(None, help="Owner email for <itunes:email>"),
    dry_run: bool = typer.Option(False, help="Skip gh release upload and gh-pages push"),
    config_path: Optional[Path] = typer.Option(None, "--config", help="Path to config.yaml"),
) -> None:
    """Re-synthesize audio from an existing script.md without re-running LLM script generation."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    cfg = load_config(config_path)
    ep_dir = cfg.output_dir / "episodes" / topic / date

    if publish_repo:
        console.print(f"[cyan]Fetching remote script.md and metadata.json from {publish_repo}...[/cyan]")
        script_path, meta_path = fetch_remote_episode_inputs(publish_repo, topic, date, ep_dir, overwrite=True)
    else:
        script_path = ep_dir / "script.md"
        meta_path = ep_dir / "metadata.json"

    meta = revoice_from_script(
        topic=topic,
        episode_date=date,
        script_md_path=script_path,
        metadata_path=meta_path,
        ep_dir=ep_dir,
        output_dir=cfg.output_dir,
        cache_dir=cfg.cache_dir,
        config=cfg,
        tts_mode=tts,
        max_chunk_chars=max_chunk_chars,
        guid_suffix=guid_suffix,
        status_cb=lambda m: console.print(f"  {m}"),
    )
    console.print(
        f"[bold green]Revoiced ({topic} {date}):[/bold green] "
        f"{format_timestamp(meta.duration_seconds)} | engine={meta.tts_engine} | guid_suffix={meta.guid_suffix}"
    )

    if publish_repo:
        if not pages_url:
            owner, repo_name = publish_repo.split("/", 1)
            pages_url = f"https://{owner}.github.io/{repo_name}"
        feeds = publish_revoiced_to_github_pages(
            repo=publish_repo,
            pages_url=pages_url,
            topic=topic,
            episode_date=date,
            ep_dir=ep_dir,
            config=cfg,
            owner_email=owner_email,
            dry_run=dry_run,
        )
        for f in feeds:
            console.print(f"[green]Updated GitHub Pages feed:[/green] {f.name}")


@app.command()
def serve(
    host: str = typer.Option("0.0.0.0", help="Bind host"),
    port: int = typer.Option(8765, help="Bind port"),
    base_url: Optional[str] = typer.Option(None, help="Rebuild RSS with this base URL before serving"),
    config_path: Optional[Path] = typer.Option(None, "--config", help="Path to config.yaml"),
) -> None:
    """Start local HTTP Range server for Pocket Casts / Apple Podcasts subscription."""
    cfg = load_config(config_path)
    lan_ip = detect_lan_ip()
    effective_base = (base_url or f"http://{lan_ip}:{port}").rstrip("/")
    rebuild_all_feeds(cfg.output_dir, cfg, base_url_override=effective_base)

    server = create_range_server(cfg.output_dir, host=host, port=port)
    console.print("[bold green]Podcast HTTP Range Server running![/bold green]")
    console.print(f"  Android Feed : {effective_base}/feed-android.xml")
    console.print(f"  AI·Tech Feed : {effective_base}/feed-ai-tech.xml")
    console.print(f"  Combined Feed: {effective_base}/feed.xml")
    console.print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        console.print("\nStopping server...")
    finally:
        server.server_close()


@app.command("install-schedule")
def install_schedule(
    hour: int = typer.Option(7, min=0, max=23, help="Daily run hour (0-23)"),
    minute: int = typer.Option(0, min=0, max=59, help="Daily run minute (0-59)"),
    topic: Literal["all", "android", "ai-tech"] = typer.Option("all", help="Track to schedule"),
    tts: Literal["gemini", "gemini-lite", "edge"] = typer.Option("gemini", help="TTS engine"),
    install: bool = typer.Option(False, help="Copy plist to ~/Library/LaunchAgents and load via launchctl"),
    config_path: Optional[Path] = typer.Option(None, "--config", help="Path to config.yaml"),
) -> None:
    """Generate macOS launchd plist for daily automatic generation."""
    cfg = load_config(config_path)
    template_path = cfg.project_root / "scripts" / "com.newspodcast.daily.plist.template"
    template = template_path.read_text(encoding="utf-8")

    uv_bin = str(Path("/opt/homebrew/bin/uv"))
    rendered = (
        template.replace("{{UV_BIN}}", uv_bin)
        .replace("{{WORKDIR}}", str(cfg.project_root))
        .replace("{{TOPIC}}", topic)
        .replace("{{TTS}}", tts)
        .replace("{{HOUR}}", str(hour))
        .replace("{{MINUTE}}", str(minute))
        .replace("{{LOG_DIR}}", str(cfg.project_root / "data"))
    )

    out_plist = cfg.project_root / "scripts" / "com.newspodcast.daily.plist"
    out_plist.write_text(rendered, encoding="utf-8")
    console.print(f"[green]Generated plist:[/green] {out_plist}")

    launch_agents = Path.home() / "Library" / "LaunchAgents"
    target_plist = launch_agents / "com.newspodcast.daily.plist"
    if install:
        launch_agents.mkdir(parents=True, exist_ok=True)
        target_plist.write_text(rendered, encoding="utf-8")
        subprocess.run(["launchctl", "unload", str(target_plist)], check=False)
        subprocess.run(["launchctl", "load", str(target_plist)], check=True)
        console.print(f"[bold green]Installed & loaded:[/bold green] {target_plist}")
    else:
        console.print("To enable daily schedule on macOS, run:")
        console.print(f"  cp {out_plist} {target_plist}")
        console.print(f"  launchctl load {target_plist}")


if __name__ == "__main__":
    app()

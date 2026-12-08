"""RSS 2.0 + iTunes podcast feed generator for per-track and unified feeds."""

from __future__ import annotations

import html
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import format_datetime
from pathlib import Path
from urllib.parse import quote

from newspodcast.audio.duration import format_timestamp
from newspodcast.config import AppConfig
from newspodcast.feed.cover import ensure_cover_image
from newspodcast.models import EpisodeMetadata, TopicType

ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
CONTENT_NS = "http://purl.org/rss/1.0/modules/content/"
ATOM_NS = "http://www.w3.org/2005/Atom"
PODCAST_NS = "https://podcastindex.org/namespace/1.0"

ET.register_namespace("itunes", ITUNES_NS)
ET.register_namespace("content", CONTENT_NS)
ET.register_namespace("atom", ATOM_NS)
ET.register_namespace("podcast", PODCAST_NS)


def _load_episodes(output_dir: Path, topics: list[TopicType]) -> list[EpisodeMetadata]:
    episodes: list[EpisodeMetadata] = []
    for topic in topics:
        topic_dir = output_dir / "episodes" / topic
        if not topic_dir.exists():
            continue
        for meta_file in topic_dir.glob("*/metadata.json"):
            try:
                episodes.append(EpisodeMetadata.model_validate_json(meta_file.read_text(encoding="utf-8")))
            except Exception:
                continue
    episodes.sort(key=lambda e: (e.date, e.created_at), reverse=True)
    return episodes


def _render_plain_description(ep: EpisodeMetadata) -> str:
    """Render YouTube-compatible plain-text description starting with transcript link and 00:00 chapters."""
    lines = [ep.episode_summary]
    if ep.script_url:
        lines.extend(["", f"📄 전체 대본 보기: {ep.script_url}"])
    lines.extend(["", "챕터 타임스탬프:", "00:00 인트로"])
    for ch in ep.chapters:
        ts = format_timestamp(ch.start_seconds)
        lines.append(f"{ts} {ch.chapter_index}. {ch.title}")
    if ep.articles:
        lines.extend(["", "참고 기사:"])
        for art in ep.articles:
            lines.append(f"- {art.title} ({art.source}): {art.url}")
    return "\n".join(lines)


def _render_html_shownotes(ep: EpisodeMetadata) -> str:
    parts = [f"<p>{html.escape(ep.episode_summary)}</p>"]
    if ep.script_url:
        safe_script_url = html.escape(ep.script_url, quote=True)
        link_line = f'<a href="{safe_script_url}">📄 전체 대본 보기</a>'
        if ep.transcript_txt_url:
            safe_txt_url = html.escape(ep.transcript_txt_url, quote=True)
            link_line += f' · <a href="{safe_txt_url}">YouTube 자막용 텍스트(.txt)</a>'
        parts.append(f"<p>{link_line}</p>")
    parts.append("<h3>챕터 타임스탬프</h3><ul>")
    parts.append("<li><code>00:00</code> <strong>인트로</strong></li>")
    for ch in ep.chapters:
        ts = format_timestamp(ch.start_seconds)
        parts.append(f"<li><code>{ts}</code> <strong>{ch.chapter_index}. {html.escape(ch.title)}</strong></li>")
    parts.append("</ul><h3>참고 기사</h3><ul>")
    for art in ep.articles:
        safe_url = html.escape(art.url, quote=True)
        safe_title = html.escape(art.title)
        safe_src = html.escape(art.source)
        parts.append(f'<li><a href="{safe_url}">{safe_title}</a> ({safe_src})</li>')
    parts.append("</ul>")
    return "".join(parts)


def _build_feed_xml(
    feed_filename: str,
    title: str,
    description: str,
    cover_filename: str,
    episodes: list[EpisodeMetadata],
    base_url: str,
    config: AppConfig,
    owner_email: str = "",
) -> bytes:
    clean_base = base_url.rstrip("/")
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")

    ET.SubElement(channel, "title").text = title
    ET.SubElement(channel, "link").text = clean_base
    ET.SubElement(channel, "description").text = description
    ET.SubElement(channel, "language").text = config.feed.language
    ET.SubElement(
        channel,
        f"{{{ATOM_NS}}}link",
        {
            "href": f"{clean_base}/{quote(feed_filename)}",
            "rel": "self",
            "type": "application/rss+xml",
        },
    )
    ET.SubElement(channel, f"{{{ITUNES_NS}}}author").text = config.feed.author
    if owner_email:
        owner_el = ET.SubElement(channel, f"{{{ITUNES_NS}}}owner")
        ET.SubElement(owner_el, f"{{{ITUNES_NS}}}name").text = config.feed.author
        ET.SubElement(owner_el, f"{{{ITUNES_NS}}}email").text = owner_email
    ET.SubElement(channel, f"{{{ITUNES_NS}}}explicit").text = "false"

    cover_url = f"{clean_base}/{quote(cover_filename)}"
    ET.SubElement(channel, f"{{{ITUNES_NS}}}image", {"href": cover_url})
    img = ET.SubElement(channel, "image")
    ET.SubElement(img, "url").text = cover_url
    ET.SubElement(img, "title").text = title
    ET.SubElement(img, "link").text = clean_base

    cat = ET.SubElement(channel, f"{{{ITUNES_NS}}}category", {"text": "Technology"})
    ET.SubElement(cat, f"{{{ITUNES_NS}}}category", {"text": "Tech News"})

    for ep in episodes:
        item = ET.SubElement(channel, "item")
        ep_url_path = f"episodes/{ep.topic}/{ep.date}/{quote(ep.audio_filename)}"
        enclosure_url = ep.audio_url or f"{clean_base}/{ep_url_path}"

        guid_value = f"{ep.topic}-{ep.date}-{ep.guid_suffix}" if ep.guid_suffix else f"{ep.topic}-{ep.date}"
        ET.SubElement(item, "title").text = f"[{ep.date}] {ep.episode_title}"
        ET.SubElement(item, "guid", {"isPermaLink": "false"}).text = guid_value
        pub_dt = ep.created_at if ep.created_at.tzinfo else ep.created_at.replace(tzinfo=timezone.utc)
        ET.SubElement(item, "pubDate").text = format_datetime(pub_dt)
        ET.SubElement(item, "description").text = _render_plain_description(ep)
        ET.SubElement(item, f"{{{ITUNES_NS}}}summary").text = ep.episode_summary
        ET.SubElement(item, f"{{{ITUNES_NS}}}duration").text = str(max(1, int(round(ep.duration_seconds))))
        ET.SubElement(item, f"{{{CONTENT_NS}}}encoded").text = _render_html_shownotes(ep)
        ET.SubElement(
            item,
            "enclosure",
            {
                "url": enclosure_url,
                "length": str(ep.audio_size_bytes),
                "type": "audio/mpeg",
            },
        )
        if ep.transcript_vtt_url:
            ET.SubElement(
                item,
                f"{{{PODCAST_NS}}}transcript",
                {
                    "url": ep.transcript_vtt_url,
                    "type": "text/vtt",
                    "language": config.feed.language,
                    "rel": "captions",
                },
            )

    ET.indent(rss, space="  ")
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


def rebuild_all_feeds(
    output_dir: Path,
    config: AppConfig,
    base_url_override: str | None = None,
    owner_email_override: str | None = None,
) -> list[Path]:
    """Ensure cover art exists and rebuild feed-android.xml, feed-ai-tech.xml, and feed.xml."""
    output_dir.mkdir(parents=True, exist_ok=True)
    base_url = (base_url_override or config.feed.base_url).rstrip("/")
    owner_email = (owner_email_override if owner_email_override is not None else config.feed.owner_email).strip()

    ensure_cover_image(
        output_dir / "cover-android.png",
        title="Android Daily Brief",
        subtitle="Kotlin · Compose · Mobile AI",
        accent_color=(61, 220, 132),
    )
    ensure_cover_image(
        output_dir / "cover-ai-tech.png",
        title="AI & Tech Deep Dive",
        subtitle="GeekNews · Hacker News · AI",
        accent_color=(99, 179, 237),
    )
    ensure_cover_image(
        output_dir / "cover-all.png",
        title="NewsPodcast Daily",
        subtitle="Android & AI Tech Podcast",
        accent_color=(167, 139, 250),
    )

    feed_specs = [
        (
            "feed-android.xml",
            config.tracks["android"].title,
            config.tracks["android"].description,
            "cover-android.png",
            ["android"],
        ),
        (
            "feed-ai-tech.xml",
            config.tracks["ai-tech"].title,
            config.tracks["ai-tech"].description,
            "cover-ai-tech.png",
            ["ai-tech"],
        ),
        (
            "feed.xml",
            config.feed.combined_title,
            config.feed.combined_description,
            "cover-all.png",
            ["android", "ai-tech"],
        ),
    ]

    generated: list[Path] = []
    for filename, title, desc, cover_name, topics in feed_specs:
        episodes = _load_episodes(output_dir, topics)  # type: ignore[arg-type]
        xml_bytes = _build_feed_xml(
            filename,
            title,
            desc,
            cover_name,
            episodes,
            base_url,
            config,
            owner_email=owner_email,
        )
        feed_path = output_dir / filename
        feed_path.write_bytes(xml_bytes)
        generated.append(feed_path)

    return generated

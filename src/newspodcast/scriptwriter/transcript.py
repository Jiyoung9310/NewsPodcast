"""Transcript renderers: YouTube auto-sync text, chapter-anchored WebVTT, and HTML web page."""

from __future__ import annotations

import html
import re

from newspodcast.audio.duration import format_timestamp
from newspodcast.config import AppConfig
from newspodcast.models import ChapterScript, ChapterTimestamp, EpisodeMetadata

_BACKCHANNEL_RE = re.compile(r"\|([^|]+)\|")
_INLINE_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def clean_spoken_text(text: str) -> str:
    """Strip |...| backchannels and <...> vocal tags for plain-text/VTT subtitles."""
    cleaned = _BACKCHANNEL_RE.sub(" ", text)
    cleaned = _INLINE_TAG_RE.sub(" ", cleaned)
    return _WS_RE.sub(" ", cleaned).strip()


def render_youtube_transcript_txt(chapters: list[ChapterScript]) -> str:
    """Render clean plain-text transcript for YouTube Studio 'Upload without timing'."""
    blocks: list[str] = []
    for ch in chapters:
        lines: list[str] = []
        for turn in ch.turns:
            cleaned = clean_spoken_text(turn.text)
            if cleaned:
                lines.append(cleaned)
        if lines:
            blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def format_vtt_timestamp(seconds: float) -> str:
    """Format seconds as HH:MM:SS.mmm for WebVTT cues."""
    ms_total = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}.{ms:03d}"


def render_webvtt(
    chapters: list[ChapterScript],
    timestamps: list[ChapterTimestamp],
    config: AppConfig,
) -> str:
    """Render chapter-anchored WebVTT captions compatible with <podcast:transcript>."""
    host_name = config.hosts.host_name
    expert_name = config.hosts.expert_name
    ts_by_idx = {t.chapter_index: t for t in timestamps}

    cues: list[str] = ["WEBVTT", ""]
    for ch in chapters:
        ts = ts_by_idx.get(ch.chapter_index)
        if ts is None or ts.duration_seconds <= 0:
            continue

        cleaned_turns: list[tuple[str, str]] = []
        for turn in ch.turns:
            txt = clean_spoken_text(turn.text)
            if txt:
                speaker_name = host_name if turn.speaker == "host" else expert_name
                cleaned_turns.append((speaker_name, txt))

        if not cleaned_turns:
            continue

        total_chars = sum(len(txt) for _, txt in cleaned_turns)
        if total_chars <= 0:
            continue

        cursor = ts.start_seconds
        chapter_end = ts.start_seconds + ts.duration_seconds

        for idx, (speaker_name, txt) in enumerate(cleaned_turns):
            if idx == len(cleaned_turns) - 1:
                cue_end = chapter_end
            else:
                share = (len(txt) / total_chars) * ts.duration_seconds
                cue_end = min(chapter_end, cursor + max(0.5, share))
            if cue_end <= cursor:
                cue_end = cursor + 0.5

            cues.append(f"{format_vtt_timestamp(cursor)} --> {format_vtt_timestamp(cue_end)}")
            cues.append(f"{speaker_name}: {txt}")
            cues.append("")
            cursor = cue_end

    return "\n".join(cues)


def _format_html_dialogue(text: str) -> str:
    stripped = _INLINE_TAG_RE.sub(" ", text)
    parts: list[str] = []
    last = 0
    for match in _BACKCHANNEL_RE.finditer(stripped):
        before = _WS_RE.sub(" ", stripped[last : match.start()])
        if before:
            parts.append(html.escape(before))
        reaction = _WS_RE.sub(" ", match.group(1)).strip()
        if reaction:
            parts.append(f'<span class="reaction">{html.escape(reaction)}</span>')
        last = match.end()
    tail = _WS_RE.sub(" ", stripped[last:])
    if tail:
        parts.append(html.escape(tail))
    return " ".join(p.strip() for p in parts if p.strip())


def render_script_html(
    metadata: EpisodeMetadata,
    chapters: list[ChapterScript],
    config: AppConfig,
) -> str:
    """Render mobile-friendly HTML transcript page with audio player and download links."""
    host_name = config.hosts.host_name
    expert_name = config.hosts.expert_name
    audio_src = html.escape(metadata.audio_url or metadata.audio_filename, quote=True)

    chapter_links = [
        '<li><a href="#intro"><code>00:00</code> 인트로</a></li>'
    ]
    for ch_ts in metadata.chapters:
        ts_str = format_timestamp(ch_ts.start_seconds)
        chapter_links.append(
            f'<li><a href="#ch-{ch_ts.chapter_index}"><code>{ts_str}</code> '
            f'{ch_ts.chapter_index}. {html.escape(ch_ts.title)}</a></li>'
        )

    chapter_sections: list[str] = []
    ts_by_idx = {t.chapter_index: t for t in metadata.chapters}
    for ch in chapters:
        ch_ts = ts_by_idx.get(ch.chapter_index)
        ts_badge = f"<code>{format_timestamp(ch_ts.start_seconds)}</code> " if ch_ts else ""
        turn_cards: list[str] = []
        for turn in ch.turns:
            is_host = turn.speaker == "host"
            speaker_name = host_name if is_host else expert_name
            role_cls = "host" if is_host else "expert"
            body_html = _format_html_dialogue(turn.text)
            if not body_html:
                continue
            turn_cards.append(
                f'<div class="turn {role_cls}">'
                f'<div class="speaker">{html.escape(speaker_name)}</div>'
                f'<div class="utterance">{body_html}</div>'
                f"</div>"
            )
        chapter_sections.append(
            f'<section id="ch-{ch.chapter_index}" class="chapter">'
            f"<h2>{ts_badge}{ch.chapter_index}. {html.escape(ch.title)}</h2>"
            + "\n".join(turn_cards)
            + "</section>"
        )

    article_items = "\n".join(
        f'<li><a href="{html.escape(a.url, quote=True)}" target="_blank" rel="noopener">'
        f"{html.escape(a.title)}</a> <span class=\"source\">({html.escape(a.source)})</span></li>"
        for a in metadata.articles
    )

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>[{html.escape(metadata.date)}] {html.escape(metadata.episode_title)}</title>
  <style>
    :root {{ color-scheme: light dark; }}
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Segoe UI", sans-serif; max-width: 820px; margin: 0 auto; padding: 1.5rem 1rem 4rem; line-height: 1.7; color: #111827; background: #f9fafb; }}
    header {{ background: #ffffff; border: 1px solid #e5e7eb; border-radius: 14px; padding: 1.25rem 1.5rem; margin-bottom: 1.5rem; }}
    h1 {{ font-size: 1.45rem; margin: 0.25rem 0 0.75rem; line-height: 1.35; }}
    .meta {{ font-size: 0.88rem; color: #6b7280; }}
    audio {{ width: 100%; margin: 1rem 0 0.75rem; }}
    .downloads {{ display: flex; flex-wrap: wrap; gap: 0.5rem; margin-top: 0.5rem; }}
    .btn {{ display: inline-block; font-size: 0.85rem; padding: 0.35rem 0.75rem; border-radius: 8px; background: #eef2ff; color: #3730a3; text-decoration: none; font-weight: 600; }}
    .toc, .refs {{ background: #ffffff; border: 1px solid #e5e7eb; border-radius: 12px; padding: 1rem 1.25rem; margin-bottom: 1.5rem; }}
    .toc ul, .refs ul {{ margin: 0.5rem 0 0; padding-left: 1.2rem; }}
    .chapter {{ margin-bottom: 2rem; }}
    .chapter h2 {{ font-size: 1.15rem; border-bottom: 2px solid #e5e7eb; padding-bottom: 0.35rem; }}
    .turn {{ background: #ffffff; border: 1px solid #e5e7eb; border-radius: 12px; padding: 0.85rem 1rem; margin: 0.65rem 0; }}
    .turn.host {{ border-left: 4px solid #3ddc84; }}
    .turn.expert {{ border-left: 4px solid #6366f1; }}
    .speaker {{ font-size: 0.82rem; font-weight: 700; color: #4b5563; margin-bottom: 0.2rem; }}
    .reaction {{ display: inline-block; background: #fef3c7; color: #92400e; font-size: 0.82rem; padding: 0.05rem 0.45rem; border-radius: 999px; margin: 0 0.2rem; }}
    code {{ background: #f3f4f6; padding: 0.1rem 0.35rem; border-radius: 4px; font-size: 0.86em; }}
    .source {{ color: #6b7280; font-size: 0.88em; }}
    @media (prefers-color-scheme: dark) {{
      body {{ background: #111827; color: #f3f4f6; }}
      header, .toc, .refs, .turn {{ background: #1f2937; border-color: #374151; }}
      .meta, .speaker, .source {{ color: #9ca3af; }}
      code {{ background: #374151; }}
      .btn {{ background: #312e81; color: #e0e7ff; }}
      .reaction {{ background: #78350f; color: #fde68a; }}
    }}
  </style>
</head>
<body>
  <header id="intro">
    <div class="meta">[{html.escape(metadata.topic)}] · {html.escape(metadata.date)} · {format_timestamp(metadata.duration_seconds)} · TTS: {html.escape(metadata.tts_engine)}</div>
    <h1>{html.escape(metadata.episode_title)}</h1>
    <p>{html.escape(metadata.episode_summary)}</p>
    <audio controls preload="metadata" src="{audio_src}"></audio>
    <div class="downloads">
      <a class="btn" href="transcript.txt" download>📄 YouTube 자막 업로드용 (.txt)</a>
      <a class="btn" href="transcript.vtt" download>💬 WebVTT 자막 (.vtt)</a>
    </div>
  </header>

  <nav class="toc">
    <strong>챕터 목차</strong>
    <ul>
      {''.join(chapter_links)}
    </ul>
  </nav>

  {''.join(chapter_sections)}

  <section class="refs">
    <strong>참고 기사</strong>
    <ul>
      {article_items}
    </ul>
  </section>
</body>
</html>
"""

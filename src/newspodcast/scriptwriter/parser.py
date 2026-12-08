"""Parser converting rendered script.md back into structured ChapterScript objects."""

from __future__ import annotations

import re

from newspodcast.config import AppConfig
from newspodcast.models import ChapterScript, DialogueTurn
from newspodcast.scriptwriter.generator import sanitize_turn_text

_CHAPTER_HEADING_RE = re.compile(r"^##\s+(\d+)\.\s+(.+?)\s*$")
_TURN_RE = re.compile(r"^\*\*(.+?)\*\*:\s*(.+?)\s*$")


def parse_script_markdown(md_text: str, config: AppConfig) -> list[ChapterScript]:
    """Parse script.md into ChapterScript objects while preserving turns and chapter structure."""
    host_name = config.hosts.host_name
    expert_name = config.hosts.expert_name

    chapters: list[ChapterScript] = []
    current_chapter: ChapterScript | None = None

    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        heading_match = _CHAPTER_HEADING_RE.match(line)
        if heading_match:
            if current_chapter is not None:
                chapters.append(current_chapter)
            ch_idx = int(heading_match.group(1))
            ch_title = heading_match.group(2).strip()
            current_chapter = ChapterScript(
                chapter_index=ch_idx,
                title=ch_title,
                turns=[],
            )
            continue

        turn_match = _TURN_RE.match(line)
        if turn_match and current_chapter is not None:
            speaker_label = turn_match.group(1).strip()
            raw_utterance = turn_match.group(2).strip()
            cleaned = sanitize_turn_text(raw_utterance, host_name, expert_name)
            if not cleaned:
                continue

            if speaker_label == host_name or speaker_label.lower() == "host":
                speaker = "host"
                style = "casual, warm podcast host"
            else:
                speaker = "expert"
                style = "casual, friendly podcast co-host"

            current_chapter.turns.append(
                DialogueTurn(speaker=speaker, text=cleaned, style=style)
            )

    if current_chapter is not None:
        chapters.append(current_chapter)

    return [ch for ch in chapters if ch.turns]

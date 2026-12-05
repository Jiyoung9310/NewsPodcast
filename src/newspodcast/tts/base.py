"""Base TTS abstraction, smart turn chunking, and deterministic disk caching."""

from __future__ import annotations

import hashlib
import json
import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path

from newspodcast.models import ChapterScript, DialogueTurn

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|(?<=다\.)\s+|(?<=요\.)\s+")


def _split_oversized_turn(turn: DialogueTurn, max_chars: int) -> list[DialogueTurn]:
    """Split a single turn exceeding max_chars cleanly on sentence boundaries."""
    text = turn.text.strip()
    if len(text) <= max_chars:
        return [turn]

    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]
    if len(sentences) <= 1:
        # Hard word/char split fallback
        parts: list[DialogueTurn] = []
        for idx in range(0, len(text), max_chars):
            parts.append(
                DialogueTurn(
                    speaker=turn.speaker,
                    text=text[idx : idx + max_chars].strip(),
                    style=turn.style,
                )
            )
        return parts

    chunks: list[DialogueTurn] = []
    buf = ""
    for sent in sentences:
        if len(sent) > max_chars:
            if buf:
                chunks.append(DialogueTurn(speaker=turn.speaker, text=buf, style=turn.style))
                buf = ""
            for idx in range(0, len(sent), max_chars):
                chunks.append(
                    DialogueTurn(
                        speaker=turn.speaker,
                        text=sent[idx : idx + max_chars].strip(),
                        style=turn.style,
                    )
                )
            continue

        candidate = f"{buf} {sent}".strip() if buf else sent
        if len(candidate) <= max_chars:
            buf = candidate
        else:
            if buf:
                chunks.append(DialogueTurn(speaker=turn.speaker, text=buf, style=turn.style))
            buf = sent

    if buf:
        chunks.append(DialogueTurn(speaker=turn.speaker, text=buf, style=turn.style))
    return chunks


def chunk_turns(turns: list[DialogueTurn], max_chars: int = 1100) -> list[list[DialogueTurn]]:
    """Group dialogue turns into chunks of at most max_chars characters."""
    normalized: list[DialogueTurn] = []
    for turn in turns:
        if turn.text.strip():
            normalized.extend(_split_oversized_turn(turn, max_chars))

    if not normalized:
        return []

    chunks: list[list[DialogueTurn]] = []
    current_chunk: list[DialogueTurn] = []
    current_len = 0

    for turn in normalized:
        turn_len = len(turn.text)
        if current_chunk and (current_len + turn_len) > max_chars:
            chunks.append(current_chunk)
            current_chunk = [turn]
            current_len = turn_len
        else:
            current_chunk.append(turn)
            current_len += turn_len

    if current_chunk:
        chunks.append(current_chunk)
    return chunks


def compute_chunk_hash(
    engine_id: str,
    model_id: str,
    voices: tuple[str, str],
    turns: list[DialogueTurn],
) -> str:
    payload = {
        "engine": engine_id,
        "model": model_id,
        "voices": list(voices),
        "turns": [t.model_dump() for t in turns],
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class TTSEngine(ABC):
    engine_id: str
    model_id: str
    voices: tuple[str, str]

    @abstractmethod
    def synthesize_chunk(self, turns: list[DialogueTurn]) -> bytes:
        """Synthesize a list of DialogueTurns into 24kHz mono 16-bit PCM WAV bytes."""

    def synthesize_chapters(
        self,
        chapters: list[ChapterScript],
        chunks_dir: Path,
        max_chunk_chars: int = 1100,
        on_chunk_done: Callable[[int, int, int, bool], None] | None = None,
    ) -> list[tuple[int, str, list[Path]]]:
        """Synthesize all chapters with per-chunk disk caching.

        Returns list of (chapter_index, chapter_title, list_of_wav_paths).
        """
        chunks_dir.mkdir(parents=True, exist_ok=True)
        chapter_results: list[tuple[int, str, list[Path]]] = []

        for chapter in chapters:
            turn_chunks = chunk_turns(chapter.turns, max_chars=max_chunk_chars)
            wav_paths: list[Path] = []
            total_parts = len(turn_chunks)
            for part_idx, chunk in enumerate(turn_chunks, start=1):
                chunk_hash = compute_chunk_hash(self.engine_id, self.model_id, self.voices, chunk)
                wav_path = chunks_dir / f"ch{chapter.chapter_index:02d}_p{part_idx:02d}_{chunk_hash[:10]}.wav"
                cache_hit = wav_path.exists() and wav_path.stat().st_size > 44
                if not cache_hit:
                    wav_bytes = self.synthesize_chunk(chunk)
                    wav_path.write_bytes(wav_bytes)
                wav_paths.append(wav_path)
                if on_chunk_done:
                    on_chunk_done(chapter.chapter_index, part_idx, total_parts, cache_hit)
            chapter_results.append((chapter.chapter_index, chapter.title, wav_paths))

        return chapter_results

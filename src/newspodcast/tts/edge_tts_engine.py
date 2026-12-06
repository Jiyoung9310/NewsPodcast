"""Free Edge-TTS adapter normalizing turns into 24kHz mono WAV chunks."""

from __future__ import annotations

import asyncio
import io
import re
import subprocess
import tempfile
import wave
from pathlib import Path

import edge_tts

from newspodcast.audio.mixer import resolve_ffmpeg
from newspodcast.models import DialogueTurn
from newspodcast.tts.base import TTSEngine

_BACKCHANNEL_RE = re.compile(r"\|[^|]+\|")
_INLINE_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def clean_text_for_edge_tts(text: str) -> str:
    """Strip Gemini backchannels (|...|) and inline vocal tags (<laugh>) before Edge-TTS."""
    cleaned = _BACKCHANNEL_RE.sub(" ", text)
    cleaned = _INLINE_TAG_RE.sub(" ", cleaned)
    return _WS_RE.sub(" ", cleaned).strip()


class EdgeTTSEngine(TTSEngine):
    def __init__(
        self,
        host_voice: str = "ko-KR-SunHiNeural",
        expert_voice: str = "ko-KR-InJoonNeural",
        turn_pause_ms: int = 200,
    ) -> None:
        self.engine_id = "edge"
        self.model_id = "edge-tts"
        self.host_voice = host_voice
        self.expert_voice = expert_voice
        self.voices = (host_voice, expert_voice)
        self.turn_pause_ms = turn_pause_ms

    def synthesize_chunk(self, turns: list[DialogueTurn]) -> bytes:
        return asyncio.run(self._synthesize_chunk_async(turns))

    async def _synthesize_chunk_async(self, turns: list[DialogueTurn]) -> bytes:
        ffmpeg_bin = resolve_ffmpeg()
        sample_rate = 24000
        silence_frames = int(sample_rate * (self.turn_pause_ms / 1000.0))
        silence_pcm = b"\x00\x00" * silence_frames

        pcm_parts: list[bytes] = []
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_root = Path(tmp_dir)
            for idx, turn in enumerate(turns):
                text = clean_text_for_edge_tts(turn.text)
                if not text:
                    continue
                voice = self.host_voice if turn.speaker == "host" else self.expert_voice
                mp3_path = tmp_root / f"turn_{idx}.mp3"
                wav_path = tmp_root / f"turn_{idx}.wav"

                comm = edge_tts.Communicate(text, voice)
                await comm.save(str(mp3_path))

                subprocess.run(
                    [
                        ffmpeg_bin,
                        "-y",
                        "-i",
                        str(mp3_path),
                        "-ar",
                        str(sample_rate),
                        "-ac",
                        "1",
                        "-sample_fmt",
                        "s16",
                        str(wav_path),
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                with wave.open(str(wav_path), "rb") as wf:
                    pcm_parts.append(wf.readframes(wf.getnframes()))
                pcm_parts.append(silence_pcm)

        buf = io.BytesIO()
        with wave.open(buf, "wb") as out_wf:
            out_wf.setnchannels(1)
            out_wf.setsampwidth(2)
            out_wf.setframerate(sample_rate)
            out_wf.writeframes(b"".join(pcm_parts))
        return buf.getvalue()

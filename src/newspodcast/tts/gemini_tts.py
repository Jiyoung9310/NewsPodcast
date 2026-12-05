"""Gemini 3.8 Flash / Flash-Lite TTS multi-speaker adapter (v1beta)."""

from __future__ import annotations

import base64
import logging
import time

from google import genai

from newspodcast.models import DialogueTurn
from newspodcast.tts.base import TTSEngine

logger = logging.getLogger(__name__)


class GeminiTTSEngine(TTSEngine):
    def __init__(
        self,
        model_name: str = "gemini-3.8-flash-tts",
        host_voice: str = "Kore",
        expert_voice: str = "Puck",
        api_key: str | None = None,
        max_retries: int = 4,
    ) -> None:
        self.engine_id = "gemini-lite" if "lite" in model_name else "gemini"
        self.model_id = model_name
        self.host_voice = host_voice
        self.expert_voice = expert_voice
        self.voices = (host_voice, expert_voice)
        self.max_retries = max_retries
        # v1beta is required for Gemini 3.8 TTS speech_config / speech_metadata
        kwargs: dict = {"http_options": {"api_version": "v1beta"}}
        if api_key:
            kwargs["api_key"] = api_key
        self.client = genai.Client(**kwargs)

    def synthesize_chunk(self, turns: list[DialogueTurn]) -> bytes:
        content_items = []
        for turn in turns:
            speaker_label = "Host" if turn.speaker == "host" else "Expert"
            default_style = "warm, curious" if turn.speaker == "host" else "calm, analytical"
            content_items.append(
                {
                    "type": "text",
                    "text": turn.text.strip(),
                    "annotations": [
                        {
                            "type": "speech_metadata",
                            "speaker": speaker_label,
                            "style": (turn.style or default_style).strip(),
                        }
                    ],
                }
            )

        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                interaction = self.client.interactions.create(
                    model=self.model_id,
                    input=[{"type": "user_input", "content": content_items}],
                    response_format={"type": "audio"},
                    generation_config={
                        "speech_config": {
                            "speakers": [
                                {"speaker": "Host", "voice": self.host_voice},
                                {"speaker": "Expert", "voice": self.expert_voice},
                            ]
                        }
                    },
                )
                if not interaction.output_audio or not interaction.output_audio.data:
                    raise RuntimeError("Gemini TTS returned empty output_audio")
                return base64.b64decode(interaction.output_audio.data)
            except Exception as exc:
                last_exc = exc
                if attempt == self.max_retries:
                    break
                delay = 2 ** attempt
                logger.warning(
                    "Gemini TTS attempt %d/%d failed (%s); retrying in %ds",
                    attempt,
                    self.max_retries,
                    exc,
                    delay,
                )
                time.sleep(delay)

        assert last_exc is not None
        raise last_exc

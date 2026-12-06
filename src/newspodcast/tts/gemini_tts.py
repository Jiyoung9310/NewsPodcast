"""Gemini 3.8 Flash / Flash-Lite TTS multi-speaker adapter (v1beta)."""

from __future__ import annotations

import base64
import logging
import time

from google import genai

from newspodcast.config import disable_interactions_retry
from newspodcast.models import DialogueTurn
from newspodcast.tts.base import TTSEngine

logger = logging.getLogger(__name__)


class GeminiTTSEngine(TTSEngine):
    def __init__(
        self,
        model_name: str = "gemini-3.8-flash-tts",
        host_voice: str = "en-us-jori",
        expert_voice: str = "en-us-mako",
        api_key: str | None = None,
        max_retries: int = 4,
        chunk_delay_seconds: float = 12.0,
        fallback_engines: list[TTSEngine] | None = None,
    ) -> None:
        self.engine_id = "gemini-lite" if "lite" in model_name else "gemini"
        self.model_id = model_name
        self.host_voice = host_voice
        self.expert_voice = expert_voice
        self.voices = (host_voice, expert_voice)
        self.max_retries = max_retries
        self.chunk_delay_seconds = chunk_delay_seconds
        self.fallback_engines = list(fallback_engines or [])
        self._last_call_monotonic: float | None = None
        # v1beta is required for Gemini 3.8 TTS speech_config / speech_metadata
        kwargs: dict = {"http_options": {"api_version": "v1beta"}}
        if api_key:
            kwargs["api_key"] = api_key
        self.client = genai.Client(**kwargs)
        disable_interactions_retry(self.client)

    @staticmethod
    def _is_rate_limit_error(exc: Exception) -> bool:
        msg = str(exc).upper()
        return "429" in msg or "RESOURCE_EXHAUSTED" in msg or "RATE" in msg or "QUOTA" in msg

    @staticmethod
    def _is_daily_quota_error(exc: Exception) -> bool:
        msg = str(exc).lower()
        return "per day" in msg or ("429" in msg and "retry in" in msg and ("h" in msg or "day" in msg))

    def _pace_before_call(self) -> None:
        if self.chunk_delay_seconds <= 0 or self._last_call_monotonic is None:
            return
        elapsed = time.monotonic() - self._last_call_monotonic
        remaining = self.chunk_delay_seconds - elapsed
        if remaining > 0:
            logger.info("Pacing Gemini TTS request (sleeping %.1fs to respect free-tier RPM)...", remaining)
            time.sleep(remaining)

    def synthesize_chunk(self, turns: list[DialogueTurn]) -> bytes:
        content_items = []
        for turn in turns:
            speaker_label = "Host" if turn.speaker == "host" else "Expert"
            default_style = "casual, warm podcast host" if turn.speaker == "host" else "casual, friendly podcast co-host"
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

        rate_limit_delays = [15, 30, 45, 60]
        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                self._pace_before_call()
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
                    timeout=120.0,
                )
                self._last_call_monotonic = time.monotonic()
                if not interaction.output_audio or not interaction.output_audio.data:
                    raise RuntimeError("Gemini TTS returned empty output_audio")
                return base64.b64decode(interaction.output_audio.data)
            except Exception as exc:
                self._last_call_monotonic = time.monotonic()
                last_exc = exc
                if self._is_daily_quota_error(exc) or attempt == self.max_retries:
                    break
                delay = (
                    rate_limit_delays[min(attempt - 1, len(rate_limit_delays) - 1)]
                    if self._is_rate_limit_error(exc)
                    else 2 ** attempt
                )
                logger.warning(
                    "Gemini TTS attempt %d/%d failed (%s); retrying in %ds",
                    attempt,
                    self.max_retries,
                    exc,
                    delay,
                )
                time.sleep(delay)

        for fb in self.fallback_engines:
            try:
                logger.warning(
                    "Gemini TTS (%s) exhausted retries (%s); falling back to %s (%s)",
                    self.model_id,
                    last_exc,
                    fb.engine_id,
                    fb.model_id,
                )
                return fb.synthesize_chunk(turns)
            except Exception as fb_exc:
                logger.warning("Fallback TTS %s failed: %s", fb.model_id, fb_exc)
                last_exc = fb_exc

        assert last_exc is not None
        raise last_exc

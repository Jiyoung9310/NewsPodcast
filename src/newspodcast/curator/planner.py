"""Gemini 3.8 Flash episode curator and chapter outline planner."""

from __future__ import annotations

import logging
from typing import Protocol

from google import genai

from newspodcast.config import AppConfig
from newspodcast.models import EpisodeOutline, NewsItem, TopicType

logger = logging.getLogger(__name__)

ANDROID_CHAPTER_WEIGHTS = [0.10, 0.42, 0.33, 0.15]
AI_TECH_CHAPTER_WEIGHTS = [0.07, 0.32, 0.28, 0.22, 0.11]


class OutlinePlanner(Protocol):
    def plan_outline(
        self,
        topic: TopicType,
        candidates: list[NewsItem],
        target_minutes: int,
        config: AppConfig,
    ) -> EpisodeOutline: ...


class GeminiOutlinePlanner:
    def __init__(self, api_key: str | None = None) -> None:
        self.client = genai.Client(api_key=api_key) if api_key else genai.Client()

    def plan_outline(
        self,
        topic: TopicType,
        candidates: list[NewsItem],
        target_minutes: int,
        config: AppConfig,
    ) -> EpisodeOutline:
        track = config.tracks[topic]
        total_chars = max(800, target_minutes * track.chars_per_minute)
        weights = ANDROID_CHAPTER_WEIGHTS if topic == "android" else AI_TECH_CHAPTER_WEIGHTS
        chapter_targets = [max(250, int(total_chars * w)) for w in weights]

        top_candidates = candidates[:35]
        candidate_lines = []
        for item in top_candidates:
            also = f" (also on: {', '.join(item.also_seen_on)})" if item.also_seen_on else ""
            candidate_lines.append(
                f"- ID: {item.id}\n"
                f"  Title: {item.title}\n"
                f"  Source: {item.source}{also} | Score: {item.priority_score} | Points: {item.points}\n"
                f"  Published: {item.published_at.isoformat()}\n"
                f"  Summary: {item.summary[:400]}"
            )
        candidates_block = "\n".join(candidate_lines)

        if topic == "android":
            system_instruction = (
                "You are the executive producer of a Korean podcast for Android app developers.\n"
                "Select the most impactful, practical stories from the candidates and design a 4-chapter outline:\n"
                f"1) 오프닝 & 모바일 헤드라인 (target_chars={chapter_targets[0]})\n"
                f"2) 코어 안드로이드·코틀린·컴포즈 딥다이브 (target_chars={chapter_targets[1]})\n"
                f"3) 생태계·툴링·온디바이스 AI & 커뮤니티 반응 (target_chars={chapter_targets[2]})\n"
                f"4) 단신 라운드업 & 클로징 (target_chars={chapter_targets[3]})\n"
                "Rules:\n"
                "- Select 6 to 10 distinct articles if available (or all available if fewer).\n"
                "- Deduplicate overlapping topics; never assign the exact same story twice.\n"
                "- Use exact article IDs from the candidate list.\n"
                "- Write episode_title, episode_summary, chapter titles, and key_points in natural Korean."
            )
        else:
            system_instruction = (
                "You are the executive producer of a Korean daily AI & Tech developer podcast.\n"
                "Select the most insightful stories from the candidates and design a 5-chapter outline:\n"
                f"1) 오프닝 & 오늘의 테크 헤드라인 (target_chars={chapter_targets[0]})\n"
                f"2) AI 모델·에이전트·개발자 도구 심층 분석 (target_chars={chapter_targets[1]})\n"
                f"3) 소프트웨어 엔지니어링 & 빅테크 트렌드 (target_chars={chapter_targets[2]})\n"
                f"4) GeekNews & Hacker News 커뮤니티 화제와 댓글 인사이트 (target_chars={chapter_targets[3]})\n"
                f"5) 퀵 라운드업 & 클로징 (target_chars={chapter_targets[4]})\n"
                "Rules:\n"
                "- Select 10 to 15 distinct articles if available (or all available if fewer).\n"
                "- Deduplicate overlapping topics and balance AI depth with practical developer relevance.\n"
                "- Use exact article IDs from the candidate list.\n"
                "- Write episode_title, episode_summary, chapter titles, and key_points in natural Korean."
            )

        prompt = (
            f"Track: {track.title}\n"
            f"Target total episode duration: ~{target_minutes} minutes (~{total_chars} Korean characters).\n\n"
            f"Candidate Articles:\n{candidates_block}"
        )

        interaction = self.client.interactions.create(
            model=config.llm.model,
            system_instruction=system_instruction,
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": EpisodeOutline.model_json_schema(),
            },
        )
        outline = EpisodeOutline.model_validate_json(interaction.output_text)
        # Ensure target_chars match our calibrated targets
        for idx, chapter in enumerate(outline.chapters):
            if idx < len(chapter_targets):
                chapter.target_chars = chapter_targets[idx]
            chapter.chapter_index = idx + 1
        return outline

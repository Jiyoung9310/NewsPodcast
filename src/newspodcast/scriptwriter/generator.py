"""Gemini 3.8 Flash chapter scriptwriter with length enforcement and markdown renderers."""

from __future__ import annotations

import logging
from typing import Protocol

from google import genai

from newspodcast.audio.duration import format_timestamp
from newspodcast.config import AppConfig
from newspodcast.models import (
    ChapterPlan,
    ChapterScript,
    DialogueTurn,
    EpisodeMetadata,
    EpisodeOutline,
    NewsItem,
    TopicType,
)

logger = logging.getLogger(__name__)


class ScriptWriter(Protocol):
    def write_episode_scripts(
        self,
        topic: TopicType,
        outline: EpisodeOutline,
        articles_by_id: dict[str, NewsItem],
        config: AppConfig,
    ) -> list[ChapterScript]: ...


def _chapter_char_count(script: ChapterScript) -> int:
    return sum(len(turn.text.strip()) for turn in script.turns)


class GeminiScriptWriter:
    def __init__(self, api_key: str | None = None) -> None:
        self.client = genai.Client(api_key=api_key) if api_key else genai.Client()

    def write_episode_scripts(
        self,
        topic: TopicType,
        outline: EpisodeOutline,
        articles_by_id: dict[str, NewsItem],
        config: AppConfig,
    ) -> list[ChapterScript]:
        scripts: list[ChapterScript] = []
        previous_tail: list[DialogueTurn] = []

        for chapter_plan in outline.chapters:
            script = self._write_chapter(
                topic=topic,
                outline=outline,
                chapter=chapter_plan,
                articles_by_id=articles_by_id,
                previous_tail=previous_tail,
                config=config,
            )
            char_len = _chapter_char_count(script)
            min_required = int(chapter_plan.target_chars * 0.75)
            if char_len < min_required:
                logger.info(
                    "Chapter %d length %d < %d (75%% of %d); expanding once.",
                    chapter_plan.chapter_index,
                    char_len,
                    min_required,
                    chapter_plan.target_chars,
                )
                script = self._expand_chapter(
                    topic=topic,
                    chapter=chapter_plan,
                    existing=script,
                    articles_by_id=articles_by_id,
                    config=config,
                )
            scripts.append(script)
            previous_tail = script.turns[-3:] if script.turns else []

        return scripts

    def _format_articles_context(
        self,
        article_ids: list[str],
        articles_by_id: dict[str, NewsItem],
    ) -> str:
        blocks = []
        for aid in article_ids:
            item = articles_by_id.get(aid)
            if not item:
                continue
            body = item.full_text or item.summary
            comments_text = ""
            if item.comments:
                comments_text = "\n  Community Comments:\n" + "\n".join(
                    f"    * {c}" for c in item.comments[:5]
                )
            blocks.append(
                f"Article [{item.id}] {item.title}\n"
                f"  Source: {item.source} | Points: {item.points}\n"
                f"  Content: {body[:3500]}"
                f"{comments_text}"
            )
        return "\n\n".join(blocks) if blocks else "(No specific article assigned; host intro/outro transition)"

    def _build_system_instruction(self, topic: TopicType, config: AppConfig) -> str:
        host_name = config.hosts.host_name
        expert_name = config.hosts.expert_name
        focus = (
            "안드로이드 앱 개발자 청취자를 위해 Kotlin, Jetpack Compose, KMP, Gradle, Play 정책, 온디바이스 AI 실무 관점을 최우선으로 깊이 있게 설명하세요."
            if topic == "android"
            else "소프트웨어 엔지니어와 AI 개발자를 위해 기술 배경, 실무 적용 포인트, 글로벌 개발자 커뮤니티 반응을 깊이 있게 분석하세요."
        )
        return (
            f"당신은 한국어 테크 팟캐스트 방송 작가입니다.\n"
            f"화자는 두 명입니다:\n"
            f"- speaker='host' ({host_name}): 청취자 눈높이에서 핵심 질문을 던지고 흐름을 이끄는 진행자\n"
            f"- speaker='expert' ({expert_name}): 시니어 안드로이드 & AI 엔지니어로 원리, 장단점, 실무 트레이드오프를 명쾌하게 풀어주는 전문가\n\n"
            f"핵심 지침:\n"
            f"1. {focus}\n"
            f"2. 모든 대사(turn.text)는 실제 귀로 듣는 자연스러운 한국어 구어체여야 합니다.\n"
            f"3. turn.text 안에 화자 이름('민지:', '준호:'), 마크다운 기호(*, #, -), 괄호 지문((웃음)), URL 주소를 절대 넣지 마세요.\n"
            f"4. 영어 고유명사/기술 용어는 한국어 문맥에서 자연스럽게 발음되도록 쓰세요(예: '젯팩 컴포즈', '코틀린 멀티플랫폼', 'API' 등).\n"
            f"5. turn.style은 짧은 영어 지시어만 사용하세요(예: 'warm, curious', 'calm, analytical', 'enthusiastic').\n"
            f"6. 꼭 필요한 순간에만 <laugh> 또는 <short pause> 같은 꺾쇠 보컬 태그를 아주 드물게 넣을 수 있습니다.\n"
            f"7. 단신 나열이 아니라 두 사람이 서로 질문·공감·반론·예시를 주고받으며 깊이 있게 대화하세요."
        )

    def _write_chapter(
        self,
        topic: TopicType,
        outline: EpisodeOutline,
        chapter: ChapterPlan,
        articles_by_id: dict[str, NewsItem],
        previous_tail: list[DialogueTurn],
        config: AppConfig,
    ) -> ChapterScript:
        articles_ctx = self._format_articles_context(chapter.article_ids, articles_by_id)
        tail_ctx = "\n".join(f"- {t.speaker}: {t.text}" for t in previous_tail) or "(에피소드 첫 챕터입니다)"
        key_points = "\n".join(f"- {p}" for p in chapter.key_points)

        prompt = (
            f"에피소드 제목: {outline.episode_title}\n"
            f"에피소드 요약: {outline.episode_summary}\n"
            f"현재 챕터 {chapter.chapter_index}/{len(outline.chapters)}: {chapter.title}\n"
            f"목표 분량: 공백 포함 약 {chapter.target_chars}자 (반드시 충분한 깊이와 예시로 이 분량을 채워주세요)\n\n"
            f"핵심 논점:\n{key_points}\n\n"
            f"이전 챕터 마지막 대사:\n{tail_ctx}\n\n"
            f"참고 기사 상세 내용:\n{articles_ctx}\n\n"
            f"위 자료를 바탕으로 자연스럽게 이어지는 2인 대화 대본을 JSON 스키마에 맞춰 생성하세요."
        )

        interaction = self.client.interactions.create(
            model=config.llm.model,
            system_instruction=self._build_system_instruction(topic, config),
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": ChapterScript.model_json_schema(),
            },
        )
        script = ChapterScript.model_validate_json(interaction.output_text)
        script.chapter_index = chapter.chapter_index
        if not script.referenced_article_ids:
            script.referenced_article_ids = list(chapter.article_ids)
        return script

    def _expand_chapter(
        self,
        topic: TopicType,
        chapter: ChapterPlan,
        existing: ChapterScript,
        articles_by_id: dict[str, NewsItem],
        config: AppConfig,
    ) -> ChapterScript:
        articles_ctx = self._format_articles_context(chapter.article_ids, articles_by_id)
        existing_text = "\n".join(f"[{t.speaker}] {t.text}" for t in existing.turns)
        prompt = (
            f"아래 챕터 대본의 현재 길이가 { _chapter_char_count(existing) }자로 목표({chapter.target_chars}자)보다 짧습니다.\n"
            f"억지 반복이나 군더더기 없이, 기사 내용에 기반한 기술적 배경, 구체적 실무 예시, 개발자 입장의 트레이드오프 토론을 추가하여 "
            f"약 {chapter.target_chars}자 수준으로 더 풍성하고 깊이 있는 2인 대담으로 확장해 주세요.\n\n"
            f"기존 대본:\n{existing_text}\n\n"
            f"참고 기사:\n{articles_ctx}"
        )
        interaction = self.client.interactions.create(
            model=config.llm.model,
            system_instruction=self._build_system_instruction(topic, config),
            input=prompt,
            response_format={
                "type": "text",
                "mime_type": "application/json",
                "schema": ChapterScript.model_json_schema(),
            },
        )
        expanded = ChapterScript.model_validate_json(interaction.output_text)
        expanded.chapter_index = chapter.chapter_index
        if not expanded.referenced_article_ids:
            expanded.referenced_article_ids = list(chapter.article_ids)
        return expanded


def render_script_markdown(
    outline: EpisodeOutline,
    chapters: list[ChapterScript],
    config: AppConfig,
) -> str:
    """Render full human-readable Korean script in Markdown."""
    host_label = config.hosts.host_name
    expert_label = config.hosts.expert_name
    lines = [
        f"# {outline.episode_title}",
        "",
        f"> {outline.episode_summary}",
        "",
    ]
    total_chars = 0
    for ch in chapters:
        lines.append(f"## {ch.chapter_index}. {ch.title}")
        lines.append("")
        for turn in ch.turns:
            speaker_name = host_label if turn.speaker == "host" else expert_label
            lines.append(f"**{speaker_name}**: {turn.text}")
            lines.append("")
            total_chars += len(turn.text)
    lines.insert(3, f"- 총 대본 길이: {total_chars:,}자")
    lines.insert(4, "")
    return "\n".join(lines)


def render_shownotes_markdown(metadata: EpisodeMetadata) -> str:
    """Render episode shownotes with MM:SS chapter timestamps and reference article links."""
    lines = [
        f"# {metadata.episode_title}",
        "",
        f"- **트랙**: `{metadata.topic}`",
        f"- **날짜**: {metadata.date}",
        f"- **총 재생 시간**: {format_timestamp(metadata.duration_seconds)}",
        f"- **TTS 엔진**: `{metadata.tts_engine}`",
        "",
        metadata.episode_summary,
        "",
        "## 챕터 타임스탬프",
        "",
    ]
    for ch in metadata.chapters:
        ts = format_timestamp(ch.start_seconds)
        lines.append(f"- `{ts}` **{ch.chapter_index}. {ch.title}**")
    lines.extend(["", "## 참고 기사 목록", ""])
    for art in metadata.articles:
        lines.append(f"- [{art.title}]({art.url}) ({art.source})")
    lines.append("")
    return "\n".join(lines)

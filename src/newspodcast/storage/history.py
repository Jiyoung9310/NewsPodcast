"""SQLite-backed broadcast history store to prevent duplicate news across episodes."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from newspodcast.models import NewsItem, TopicType


class HistoryStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS broadcasted_articles (
                    canonical_url TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    title TEXT NOT NULL,
                    episode_date TEXT NOT NULL,
                    broadcasted_at TEXT NOT NULL,
                    PRIMARY KEY (canonical_url, topic)
                )
                """
            )
            conn.commit()

    def is_seen(self, canonical_url: str, topic: TopicType) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM broadcasted_articles WHERE canonical_url = ? AND topic = ? LIMIT 1",
                (canonical_url, topic),
            ).fetchone()
            return row is not None

    def filter_unseen(self, items: list[NewsItem], topic: TopicType) -> list[NewsItem]:
        if not items:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT canonical_url FROM broadcasted_articles WHERE topic = ?",
                (topic,),
            ).fetchall()
            seen_urls = {r[0] for r in rows}
        return [item for item in items if item.canonical_url not in seen_urls]

    def mark_broadcasted(self, items: list[NewsItem], topic: TopicType, episode_date: str) -> None:
        if not items:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO broadcasted_articles
                    (canonical_url, topic, title, episode_date, broadcasted_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (item.canonical_url, topic, item.title, episode_date, now_iso)
                    for item in items
                ],
            )
            conn.commit()

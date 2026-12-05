"""Tests for ffmpeg audio mixing, MP3/ID3 generation, RSS feeds, and HTTP Range server."""

from __future__ import annotations

import io
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

from mutagen.id3 import ID3

from newspodcast.audio.duration import format_timestamp
from newspodcast.audio.mixer import generate_chime_wav, mix_episode_audio
from newspodcast.config import load_config
from newspodcast.feed.rss_builder import rebuild_all_feeds
from newspodcast.feed.server import RangeHTTPRequestHandler
from newspodcast.models import ArticleRef, EpisodeMetadata


class _FakeSocket:
    def __init__(self, raw_request: bytes) -> None:
        self._rfile = io.BytesIO(raw_request)
        self._wfile = io.BytesIO()

    def makefile(self, mode: str, *args, **kwargs):  # noqa: ANN002, ANN003, ANN201
        return self._rfile if "r" in mode else self._wfile

    def sendall(self, data: bytes) -> None:
        self._wfile.write(data)

    def close(self) -> None:
        pass

    @property
    def raw_response(self) -> bytes:
        return self._wfile.getvalue()


def _make_tone_wav(path: Path, seconds: float = 0.6) -> Path:
    return generate_chime_wav(path, kind="transition")


def test_mix_episode_audio_and_rss_and_range_server(tmp_path: Path) -> None:
    cfg = load_config(root_dir=Path("/Users/jiyoung/workspace/NewsPotcast"))
    cfg.output_dir = tmp_path / "output"
    cfg.output_dir.mkdir(parents=True, exist_ok=True)

    # Create synthetic WAV chunks for 2 chapters
    wav_dir = tmp_path / "wavs"
    wav_dir.mkdir()
    w1 = _make_tone_wav(wav_dir / "ch1.wav")
    w2 = _make_tone_wav(wav_dir / "ch2.wav")
    w3 = _make_tone_wav(wav_dir / "ch3.wav")

    # Ensure covers exist first
    rebuild_all_feeds(cfg.output_dir, cfg, base_url_override="http://127.0.0.1:8765")
    cover_android = cfg.output_dir / "cover-android.png"
    assert cover_android.exists()

    ep_dir = cfg.output_dir / "episodes" / "android" / "2026-12-05"
    mp3_path = ep_dir / "episode.mp3"

    duration, timestamps = mix_episode_audio(
        chapter_wavs=[
            (1, "오프닝", [w1]),
            (2, "컴포즈 심층 분석", [w2, w3]),
        ],
        output_mp3=mp3_path,
        cover_path=cover_android,
        id3_meta={
            "title": "안드로이드 테스트 에피소드",
            "artist": "NewsPodcast AI",
            "album": cfg.tracks["android"].title,
            "date": "2026-12-05",
            "comment": "요약 텍스트",
        },
    )

    assert mp3_path.exists()
    assert mp3_path.stat().st_size > 1000
    assert duration > 3.0
    assert len(timestamps) == 2
    assert timestamps[0].start_seconds > 1.0  # after intro chime
    assert timestamps[1].start_seconds > timestamps[0].start_seconds
    assert format_timestamp(65.0) == "01:05"

    tags = ID3(str(mp3_path))
    assert str(tags["TIT2"]) == "안드로이드 테스트 에피소드"
    assert any(k.startswith("APIC") for k in tags.keys())

    # Save metadata for android episode and build RSS
    meta = EpisodeMetadata(
        topic="android",
        date="2026-12-05",
        episode_title="안드로이드 테스트 에피소드",
        episode_summary="테스트 요약입니다.",
        audio_filename="episode.mp3",
        audio_size_bytes=mp3_path.stat().st_size,
        duration_seconds=duration,
        tts_engine="edge",
        chapters=timestamps,
        articles=[
            ArticleRef(
                id="a1",
                title="Compose Update",
                url="https://android-developers.googleblog.com/1",
                source="Android Developers Blog",
            )
        ],
    )
    (ep_dir / "metadata.json").write_text(meta.model_dump_json(indent=2), encoding="utf-8")

    feeds = rebuild_all_feeds(cfg.output_dir, cfg, base_url_override="http://127.0.0.1:8765")
    assert len(feeds) == 3

    android_xml = ET.fromstring((cfg.output_dir / "feed-android.xml").read_text(encoding="utf-8"))
    ai_xml = ET.fromstring((cfg.output_dir / "feed-ai-tech.xml").read_text(encoding="utf-8"))
    all_xml = ET.fromstring((cfg.output_dir / "feed.xml").read_text(encoding="utf-8"))

    android_items = android_xml.findall("./channel/item")
    ai_items = ai_xml.findall("./channel/item")
    all_items = all_xml.findall("./channel/item")

    assert len(android_items) == 1
    assert len(ai_items) == 0
    assert len(all_items) == 1

    enclosure = android_items[0].find("enclosure")
    assert enclosure is not None
    assert enclosure.attrib["url"] == "http://127.0.0.1:8765/episodes/android/2026-12-05/episode.mp3"
    assert enclosure.attrib["type"] == "audio/mpeg"

    # Test Range HTTP Request Handler (206 Partial Content) in-process without TCP sockets
    raw_req = (
        b"GET /episodes/android/2026-12-05/episode.mp3 HTTP/1.1\r\n"
        b"Host: localhost:8765\r\n"
        b"Range: bytes=0-511\r\n"
        b"\r\n"
    )
    fake_sock = _FakeSocket(raw_req)
    RangeHTTPRequestHandler(
        fake_sock,
        ("127.0.0.1", 12345),
        None,  # type: ignore[arg-type]
        directory=str(cfg.output_dir),
    )
    header_bytes, _, body = fake_sock.raw_response.partition(b"\r\n\r\n")
    header_text = header_bytes.decode("iso-8859-1")
    assert "206 Partial Content" in header_text
    assert "Content-Range: bytes 0-511/" in header_text
    assert "Accept-Ranges: bytes" in header_text
    assert len(body) == 512
    assert body == mp3_path.read_bytes()[:512]

"""Audio mixing, chime generation, -16 LUFS normalization, MP3 encoding, and ID3 tagging."""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Literal

import imageio_ffmpeg
from mutagen.id3 import APIC, COMM, ID3, TALB, TDRC, TIT2, TPE1

from newspodcast.audio.duration import get_mp3_duration, get_wav_duration
from newspodcast.models import ChapterTimestamp


def resolve_ffmpeg() -> str:
    """Return system ffmpeg if installed, otherwise bundled imageio-ffmpeg binary."""
    return shutil.which("ffmpeg") or imageio_ffmpeg.get_ffmpeg_exe()


def generate_silence_wav(path: Path, duration_sec: float, sample_rate: int = 24000) -> Path:
    n_frames = max(1, int(sample_rate * duration_sec))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * n_frames)
    return path


def generate_chime_wav(
    path: Path,
    kind: Literal["intro", "transition", "outro"] = "transition",
    sample_rate: int = 24000,
) -> Path:
    """Synthesize a soft harmonic chord chime WAV without external audio assets."""
    if kind == "intro":
        notes = [261.63, 329.63, 392.00, 523.25]  # C major arpeggio chord
        duration = 1.6
    elif kind == "outro":
        notes = [392.00, 329.63, 261.63]
        duration = 1.4
    else:
        notes = [392.00, 493.88, 587.33]  # G major gentle chime
        duration = 0.9

    n_frames = int(sample_rate * duration)
    amplitude = 0.18
    frames = bytearray()

    for i in range(n_frames):
        t = i / sample_rate
        # Smooth cosine fade-in (15%) and exponential decay tail
        attack = min(1.0, t / 0.12)
        decay = math.exp(-2.6 * (t / duration))
        env = 0.5 * (1 - math.cos(math.pi * attack)) * decay
        if i > n_frames - int(sample_rate * 0.1):
            tail_ratio = (n_frames - i) / (sample_rate * 0.1)
            env *= max(0.0, tail_ratio)

        sample_val = 0.0
        for idx, freq in enumerate(notes):
            # Slight stagger for gentle arpeggio feel
            stagger = idx * 0.06
            if t >= stagger:
                sample_val += math.sin(2.0 * math.pi * freq * (t - stagger)) / len(notes)

        pcm = max(-32767, min(32767, int(sample_val * env * amplitude * 32767)))
        frames.extend(struct.pack("<h", pcm))

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return path


def _normalize_wav_to_pcm(ffmpeg_bin: str, src: Path, dst: Path, sample_rate: int = 24000) -> Path:
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-i",
            str(src),
            "-ar",
            str(sample_rate),
            "-ac",
            "1",
            "-sample_fmt",
            "s16",
            str(dst),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return dst


def mix_episode_audio(
    chapter_wavs: list[tuple[int, str, list[Path]]],
    output_mp3: Path,
    cover_path: Path | None = None,
    id3_meta: dict | None = None,
) -> tuple[float, list[ChapterTimestamp]]:
    """Concatenate chapter WAVs with chimes, normalize to -16 LUFS, encode MP3, and write ID3 tags."""
    ffmpeg_bin = resolve_ffmpeg()
    output_mp3.parent.mkdir(parents=True, exist_ok=True)
    id3_meta = id3_meta or {}

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        intro_wav = generate_chime_wav(tmp_root / "intro.wav", "intro")
        trans_wav = generate_chime_wav(tmp_root / "transition.wav", "transition")
        outro_wav = generate_chime_wav(tmp_root / "outro.wav", "outro")
        gap_wav = generate_silence_wav(tmp_root / "gap.wav", 0.35)

        intro_dur = get_wav_duration(intro_wav)
        trans_dur = get_wav_duration(trans_wav)
        gap_dur = get_wav_duration(gap_wav)

        ordered_segments: list[Path] = [intro_wav, gap_wav]
        cursor = intro_dur + gap_dur
        timestamps: list[ChapterTimestamp] = []

        for idx, (ch_idx, ch_title, part_paths) in enumerate(chapter_wavs):
            if idx > 0:
                ordered_segments.extend([gap_wav, trans_wav, gap_wav])
                cursor += gap_dur + trans_dur + gap_dur

            ch_start = cursor
            ch_duration = 0.0
            for part_idx, raw_wav in enumerate(part_paths):
                norm_wav = tmp_root / f"norm_ch{ch_idx:02d}_p{part_idx:02d}.wav"
                _normalize_wav_to_pcm(ffmpeg_bin, raw_wav, norm_wav)
                ordered_segments.append(norm_wav)
                dur = get_wav_duration(norm_wav)
                ch_duration += dur
                cursor += dur

            timestamps.append(
                ChapterTimestamp(
                    chapter_index=ch_idx,
                    title=ch_title,
                    start_seconds=round(ch_start, 2),
                    duration_seconds=round(ch_duration, 2),
                )
            )

        ordered_segments.extend([gap_wav, outro_wav])

        # Merge raw PCM frames into one clean WAV file to avoid concat demuxer path quoting issues
        merged_wav = tmp_root / "merged.wav"
        with wave.open(str(merged_wav), "wb") as out_wf:
            out_wf.setnchannels(1)
            out_wf.setsampwidth(2)
            out_wf.setframerate(24000)
            for seg in ordered_segments:
                with wave.open(str(seg), "rb") as in_wf:
                    out_wf.writeframes(in_wf.readframes(in_wf.getnframes()))

        # Loudness normalize (-16 LUFS) and encode 128kbps 44.1kHz MP3
        subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-i",
                str(merged_wav),
                "-af",
                "loudnorm=I=-16:TP=-1.5:LRA=11",
                "-ar",
                "44100",
                "-codec:a",
                "libmp3lame",
                "-b:a",
                "128k",
                str(output_mp3),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    _write_id3_tags(output_mp3, cover_path, id3_meta)
    total_duration = get_mp3_duration(output_mp3)
    return round(total_duration, 2), timestamps


def _write_id3_tags(mp3_path: Path, cover_path: Path | None, meta: dict) -> None:
    tags = ID3()
    if meta.get("title"):
        tags.add(TIT2(encoding=3, text=str(meta["title"])))
    if meta.get("artist"):
        tags.add(TPE1(encoding=3, text=str(meta["artist"])))
    if meta.get("album"):
        tags.add(TALB(encoding=3, text=str(meta["album"])))
    if meta.get("date"):
        tags.add(TDRC(encoding=3, text=str(meta["date"])))
    if meta.get("comment"):
        tags.add(COMM(encoding=3, lang="kor", desc="Summary", text=str(meta["comment"])))
    if cover_path and cover_path.exists():
        tags.add(
            APIC(
                encoding=3,
                mime="image/png",
                type=3,
                desc="Cover",
                data=cover_path.read_bytes(),
            )
        )
    tags.save(str(mp3_path), v2_version=3)

from __future__ import annotations

import csv
import importlib
import json
import math
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast


QWEN_ASR_MODEL = "Qwen/Qwen3-ASR-1.7B"
DEFAULT_MLX_SEGMENT_SECONDS = 20 * 60
MLX_SEGMENT_SECONDS_ENV = "INTAKE_MLX_SEGMENT_SECONDS"


@dataclass(frozen=True)
class AudioSegment:
    audio_path: Path
    original_audio_path: Path
    segment_index: int | None
    start: float
    end: float | None


def day_dir(data_dir: Path, day: str) -> Path:
    return data_dir / day


def transcript_path(data_dir: Path, day: str) -> Path:
    return day_dir(data_dir, day) / f"transcript_{day}.csv"


def transcript_meta_path(data_dir: Path, day: str) -> Path:
    return day_dir(data_dir, day) / f"transcript_{day}.meta.json"


def audio_files_for_day(data_dir: Path, day: str) -> list[Path]:
    directory = day_dir(data_dir, day)
    if not directory.exists():
        return []
    return sorted(path for path in directory.glob("*.m4a") if path.is_file())


def mlx_segment_seconds() -> int:
    raw = os.environ.get(MLX_SEGMENT_SECONDS_ENV, "").strip()
    if not raw:
        return DEFAULT_MLX_SEGMENT_SECONDS
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{MLX_SEGMENT_SECONDS_ENV} must be an integer number of seconds") from exc
    if value < 60:
        raise ValueError(f"{MLX_SEGMENT_SECONDS_ENV} must be at least 60 seconds")
    return value


def audio_duration_seconds(path: Path) -> float | None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    result = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        return None
    try:
        return float(result.stdout.strip())
    except ValueError:
        return None


def segment_dir_for_audio(path: Path) -> Path:
    return path.parent / ".asr_segments" / path.stem


def segment_file_is_usable(path: Path) -> bool:
    if not path.exists() or path.stat().st_size == 0:
        return False
    duration = audio_duration_seconds(path)
    return duration is not None and duration > 0


def write_audio_segment_atomic(ffmpeg: str, source: Path, destination: Path, start: float, duration: float) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.tmp.{os.getpid()}")
    temporary.unlink(missing_ok=True)
    try:
        subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-ss",
                f"{start:.3f}",
                "-t",
                f"{max(0.1, duration):.3f}",
                "-i",
                str(source),
                "-vn",
                "-c:a",
                "copy",
                str(temporary),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if not segment_file_is_usable(temporary):
            raise RuntimeError(f"ffmpeg produced an unusable ASR segment: {temporary}")
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def split_audio_for_asr(path: Path, segment_seconds: int) -> list[AudioSegment]:
    duration = audio_duration_seconds(path)
    if duration is None or duration <= segment_seconds:
        return [AudioSegment(path, path, None, 0.0, duration)]

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return [AudioSegment(path, path, None, 0.0, duration)]

    output_dir = segment_dir_for_audio(path)
    output_dir.mkdir(parents=True, exist_ok=True)
    count = max(1, math.ceil(duration / segment_seconds))
    segments: list[AudioSegment] = []
    for index in range(count):
        start = float(index * segment_seconds)
        end = min(duration, float((index + 1) * segment_seconds))
        output = output_dir / f"{path.stem}.part{index:04d}.m4a"
        if not segment_file_is_usable(output):
            write_audio_segment_atomic(ffmpeg, path, output, start, end - start)
        segments.append(AudioSegment(output, path, index, start, end))
    return segments


def write_transcript(rows: list[dict[str, str]], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["speaker", "content"], extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({"speaker": row.get("speaker", ""), "content": row.get("content", "")})


def write_transcript_metadata(metadata: dict[str, object], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(metadata, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def _write_mlx_outputs(
    data_dir: Path,
    day: str,
    files: list[Path],
    rows: list[dict[str, str]],
    row_metadata: list[dict[str, object]],
    language_mode: str,
    status: str,
    segment_seconds: int,
) -> dict[str, object]:
    output = transcript_path(data_dir, day)
    metadata_output = transcript_meta_path(data_dir, day)
    write_transcript(rows, output)
    metadata = {
        "day": day,
        "engine": "mlx",
        "model": QWEN_ASR_MODEL,
        "status": status,
        "language_mode": language_mode,
        "detected_languages": detected_languages(row_metadata),
        "audio_files": [str(path) for path in files],
        "segment_seconds": segment_seconds,
        "rows": row_metadata,
    }
    write_transcript_metadata(metadata, metadata_output)
    return {
        "output_path": str(output),
        "metadata_path": str(metadata_output),
        "output_dir": str(output.parent),
        "detected_languages": metadata["detected_languages"],
    }


def normalize_language_mode(language: str | None = "auto") -> str:
    value = (language or "auto").strip()
    if not value or value.lower() == "auto":
        return "auto"
    return value


def forced_language_from_mode(language: str | None = "auto") -> str | None:
    mode = normalize_language_mode(language)
    return None if mode.lower() == "auto" else mode


def detected_languages(rows: list[dict[str, object]]) -> list[str]:
    values = {
        str(row.get("language", "")).strip()
        for row in rows
        if str(row.get("language", "")).strip()
    }
    return sorted(values)


def run_mock_asr(data_dir: Path, day: str, mock_text: str | None = None, language: str | None = "auto") -> dict[str, object]:
    files = audio_files_for_day(data_dir, day)
    language_mode = normalize_language_mode(language)
    row_metadata: list[dict[str, object]] = []
    rows: list[dict[str, str]] = []
    for index, path in enumerate(files):
        content = mock_text or f"Mock transcript for {path.name}."
        row_language = forced_language_from_mode(language_mode) or "mock"
        rows.append({"speaker": "", "content": content})
        row_metadata.append(
            {
                "row_index": index,
                "audio_file": str(path),
                "chunk_index": 0,
                "language": row_language,
                "start": None,
                "end": None,
                "content": content,
            }
        )
    output = transcript_path(data_dir, day)
    metadata_output = transcript_meta_path(data_dir, day)
    write_transcript(rows, output)
    metadata = {
        "day": day,
        "engine": "mock",
        "model": None,
        "language_mode": language_mode,
        "detected_languages": detected_languages(row_metadata),
        "audio_files": [str(path) for path in files],
        "rows": row_metadata,
    }
    write_transcript_metadata(metadata, metadata_output)
    return {
        "command": "asr",
        "engine": "mock",
        "day": day,
        "audio_count": len(files),
        "row_count": len(rows),
        "output_path": str(output),
        "metadata_path": str(metadata_output),
        "output_dir": str(output.parent),
        "language_mode": language_mode,
        "detected_languages": metadata["detected_languages"],
    }


def run_mlx_asr(data_dir: Path, day: str, language: str | None = "auto") -> dict[str, object]:
    try:
        mlx_qwen3_asr = importlib.import_module("mlx_qwen3_asr")
    except ImportError as exc:
        raise RuntimeError("mlx engine requires mlx-qwen3-asr to be installed in this environment") from exc

    rows: list[dict[str, str]] = []
    row_metadata: list[dict[str, object]] = []
    language_mode = normalize_language_mode(language)
    forced_language = forced_language_from_mode(language_mode)
    files = audio_files_for_day(data_dir, day)
    segment_seconds = mlx_segment_seconds()
    segment_count = 0
    for path in files:
        segments = split_audio_for_asr(path, segment_seconds)
        segment_count += len(segments)
        transcribe = cast(Any, mlx_qwen3_asr).transcribe
        kwargs: dict[str, object] = {
            "model": QWEN_ASR_MODEL,
            "verbose": False,
            "return_timestamps": False,
            "return_chunks": True,
        }
        if forced_language is not None:
            kwargs["language"] = forced_language
        for segment in segments:
            result = transcribe(str(segment.audio_path), **kwargs)
            chunks = cast(list[dict[str, object]], getattr(result, "chunks", None) or [])
            if not chunks:
                text = str(getattr(result, "text", "")).strip()
                if text:
                    chunks = [{"text": text, "chunk_index": 0, "language": getattr(result, "language", "")}]
            for fallback_index, chunk in enumerate(chunks):
                text = str(chunk.get("text", "")).strip()
                if text:
                    row_index = len(rows)
                    chunk_language = str(chunk.get("language") or getattr(result, "language", "") or "").strip()
                    chunk_index = chunk.get("chunk_index", fallback_index)
                    start = chunk.get("start")
                    end = chunk.get("end")
                    start_value = float(start) + segment.start if isinstance(start, int | float) else start
                    end_value = float(end) + segment.start if isinstance(end, int | float) else end
                    rows.append({"speaker": "", "content": text})
                    metadata_row: dict[str, object] = {
                        "row_index": row_index,
                        "audio_file": str(segment.original_audio_path),
                        "chunk_index": chunk_index,
                        "language": chunk_language,
                        "start": start_value,
                        "end": end_value,
                        "content": text,
                    }
                    if segment.segment_index is not None:
                        metadata_row.update(
                            {
                                "segment_index": segment.segment_index,
                                "segment_file": str(segment.audio_path),
                                "segment_start": segment.start,
                                "segment_end": segment.end,
                            }
                        )
                    row_metadata.append(metadata_row)
            _write_mlx_outputs(data_dir, day, files, rows, row_metadata, language_mode, "partial", segment_seconds)
    output_summary = _write_mlx_outputs(data_dir, day, files, rows, row_metadata, language_mode, "complete", segment_seconds)
    return {
        "command": "asr",
        "engine": "mlx",
        "model": QWEN_ASR_MODEL,
        "day": day,
        "audio_count": len(files),
        "segment_count": segment_count,
        "row_count": len(rows),
        "output_path": output_summary["output_path"],
        "metadata_path": output_summary["metadata_path"],
        "output_dir": output_summary["output_dir"],
        "language_mode": language_mode,
        "detected_languages": output_summary["detected_languages"],
        "user_note": "The first real transcription can take a little while because the local speech model may need to download or warm up.",
    }


def run_asr(data_dir: Path, day: str, engine: str = "mock", mock_text: str | None = None, language: str | None = "auto") -> dict[str, object]:
    if engine == "mock":
        return run_mock_asr(data_dir, day, mock_text=mock_text, language=language)
    if engine == "mlx":
        return run_mlx_asr(data_dir, day, language=language)
    raise ValueError(f"unsupported ASR engine: {engine}")


def dumps_summary(summary: dict[str, object]) -> str:
    return json.dumps(summary, indent=2, sort_keys=True)

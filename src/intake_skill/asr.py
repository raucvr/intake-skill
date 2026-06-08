from __future__ import annotations

import csv
import importlib
import json
from pathlib import Path
from typing import Any, cast


QWEN_ASR_MODEL = "Qwen/Qwen3-ASR-1.7B"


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
    for path in files:
        transcribe = cast(Any, mlx_qwen3_asr).transcribe
        kwargs: dict[str, object] = {
            "model": QWEN_ASR_MODEL,
            "verbose": False,
            "return_timestamps": False,
            "return_chunks": True,
        }
        if forced_language is not None:
            kwargs["language"] = forced_language
        result = transcribe(str(path), **kwargs)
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
                rows.append({"speaker": "", "content": text})
                row_metadata.append(
                    {
                        "row_index": row_index,
                        "audio_file": str(path),
                        "chunk_index": chunk_index,
                        "language": chunk_language,
                        "start": chunk.get("start"),
                        "end": chunk.get("end"),
                        "content": text,
                    }
                )
    output = transcript_path(data_dir, day)
    metadata_output = transcript_meta_path(data_dir, day)
    write_transcript(rows, output)
    metadata = {
        "day": day,
        "engine": "mlx",
        "model": QWEN_ASR_MODEL,
        "language_mode": language_mode,
        "detected_languages": detected_languages(row_metadata),
        "audio_files": [str(path) for path in files],
        "rows": row_metadata,
    }
    write_transcript_metadata(metadata, metadata_output)
    return {
        "command": "asr",
        "engine": "mlx",
        "model": QWEN_ASR_MODEL,
        "day": day,
        "audio_count": len(files),
        "row_count": len(rows),
        "output_path": str(output),
        "metadata_path": str(metadata_output),
        "output_dir": str(output.parent),
        "language_mode": language_mode,
        "detected_languages": metadata["detected_languages"],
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

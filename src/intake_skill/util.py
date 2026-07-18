"""Shared low-level helpers used across intake_skill modules."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path


def validate_day(value: str) -> str:
    """Validate and return a strict YYYYMMDD calendar day."""
    if len(value) != 8 or not value.isdigit():
        raise ValueError(f"date {value!r} must use YYYYMMDD")
    try:
        parsed = datetime.strptime(value, "%Y%m%d")
    except ValueError:
        raise ValueError(f"date {value} is not a real calendar day") from None
    if parsed.strftime("%Y%m%d") != value:
        raise ValueError(f"date {value} is not a real calendar day")
    return value


def audio_duration_seconds(path: Path) -> float | None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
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


def audio_stream_duration_seconds(path: Path) -> float | None:
    """Return duration only when ffprobe confirms a real audio stream."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=codec_type,duration:format=duration",
            "-of",
            "json",
            str(path),
        ],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        return None
    try:
        payload = json.loads(result.stdout)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    streams = payload.get("streams")
    if not isinstance(streams, list) or not streams:
        return None
    first_stream = streams[0]
    if not isinstance(first_stream, dict) or first_stream.get("codec_type") != "audio":
        return None
    format_payload = payload.get("format")
    candidates = [
        first_stream.get("duration"),
        format_payload.get("duration") if isinstance(format_payload, dict) else None,
    ]
    for candidate in candidates:
        if candidate is None:
            continue
        try:
            duration = float(str(candidate))
        except (TypeError, ValueError):
            continue
        if duration > 0:
            return duration
    return None


def pid_is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True

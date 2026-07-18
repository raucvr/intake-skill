from __future__ import annotations

import csv
import importlib
import json
import math
import os
import shutil
import stat
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, cast

from .sync import open_safe_day_directory, safe_day_directory, sync_lock
from .util import audio_duration_seconds, validate_day

QWEN_ASR_MODEL = "Qwen/Qwen3-ASR-1.7B"
ASR_ENGINES = ("mock", "mlx")
DEFAULT_MLX_SEGMENT_SECONDS = 20 * 60
MLX_SEGMENT_SECONDS_ENV = "INTAKE_MLX_SEGMENT_SECONDS"


@dataclass(frozen=True)
class AudioSegment:
    audio_path: Path
    original_audio_path: Path
    segment_index: int | None
    start: float
    end: float | None
    file_identity: tuple[int, int] | None = None


def day_dir(data_dir: Path, day: str) -> Path:
    return data_dir / day


def transcript_path(data_dir: Path, day: str) -> Path:
    return day_dir(data_dir, day) / f"transcript_{day}.csv"


def transcript_meta_path(data_dir: Path, day: str) -> Path:
    return day_dir(data_dir, day) / f"transcript_{day}.meta.json"


def audio_files_for_day(data_dir: Path, day: str) -> list[Path]:
    validate_day(day)
    directory = safe_day_directory(data_dir, day, create=False)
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


def segment_dir_for_audio(path: Path) -> Path:
    return path.parent / ".asr_segments" / path.stem


def segment_file_is_usable(path: Path) -> bool:
    try:
        before = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(before.st_mode):
        raise ValueError(f"refusing symlink ASR segment: {path}")
    if not stat.S_ISREG(before.st_mode):
        raise ValueError(f"refusing non-regular ASR segment: {path}")
    if before.st_size == 0:
        return False
    duration = audio_duration_seconds(path)
    try:
        after = path.lstat()
    except FileNotFoundError:
        return False
    if _file_identity(before) != _file_identity(after):
        raise RuntimeError(f"ASR segment changed while it was being validated: {path}")
    return duration is not None and duration > 0


def _file_identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _directory_open_flags() -> int:
    return os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)


def _open_directory_path_nofollow(path: Path) -> int:
    absolute = Path(os.path.abspath(os.fspath(path)))
    descriptor = os.open(os.sep, _directory_open_flags())
    try:
        for component in absolute.parts[1:]:
            next_descriptor = os.open(component, _directory_open_flags(), dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_descriptor
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _open_or_create_directory_path_nofollow(path: Path) -> int:
    absolute = Path(os.path.abspath(os.fspath(path)))
    descriptor = os.open(os.sep, _directory_open_flags())
    try:
        for component in absolute.parts[1:]:
            try:
                next_descriptor = os.open(component, _directory_open_flags(), dir_fd=descriptor)
            except FileNotFoundError:
                try:
                    os.mkdir(component, mode=0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
                next_descriptor = os.open(component, _directory_open_flags(), dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_descriptor
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _open_or_create_directory_at(parent_fd: int, name: str) -> int:
    if name in {"", ".", ".."} or os.sep in name:
        raise ValueError(f"invalid ASR segment directory component: {name!r}")
    try:
        os.mkdir(name, mode=0o700, dir_fd=parent_fd)
    except FileExistsError:
        pass
    try:
        descriptor = os.open(name, _directory_open_flags(), dir_fd=parent_fd)
    except OSError as exc:
        raise ValueError(f"refusing unsafe ASR segment directory component: {name}") from exc
    if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise ValueError(f"refusing non-directory ASR segment component: {name}")
    return descriptor


def _open_regular_file_at(directory_fd: int, name: str, display_path: Path) -> int:
    try:
        descriptor = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory_fd)
    except OSError as exc:
        raise ValueError(f"refusing unsafe ASR audio file: {display_path}") from exc
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode):
        os.close(descriptor)
        raise ValueError(f"refusing non-regular ASR audio file: {display_path}")
    return descriptor


def _duration_for_open_audio(descriptor: int) -> float | None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    os.lseek(descriptor, 0, os.SEEK_SET)
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            f"/dev/fd/{descriptor}",
        ],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        pass_fds=(descriptor,),
    )
    if result.returncode != 0:
        return None
    try:
        return float(result.stdout.strip())
    except (AttributeError, ValueError):
        return None


def _segment_state_at(
    directory_fd: int,
    name: str,
    display_path: Path,
) -> tuple[tuple[int, int] | None, bool]:
    try:
        entry = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None, False
    if stat.S_ISLNK(entry.st_mode):
        raise ValueError(f"refusing symlink ASR segment: {display_path}")
    if not stat.S_ISREG(entry.st_mode):
        raise ValueError(f"refusing non-regular ASR segment: {display_path}")
    identity = _file_identity(entry)
    descriptor = _open_regular_file_at(directory_fd, name, display_path)
    try:
        opened = os.fstat(descriptor)
        if _file_identity(opened) != identity:
            raise RuntimeError(f"ASR segment changed while it was being opened: {display_path}")
        usable = opened.st_size > 0 and (_duration_for_open_audio(descriptor) or 0) > 0
        final = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        if _file_identity(final) != identity:
            raise RuntimeError(f"ASR segment changed while it was being validated: {display_path}")
        return identity, usable
    finally:
        os.close(descriptor)


def _entry_identity_at(directory_fd: int, name: str) -> tuple[int, int] | None:
    try:
        return _file_identity(os.stat(name, dir_fd=directory_fd, follow_symlinks=False))
    except FileNotFoundError:
        return None


def _unlink_entry_if_identity(directory_fd: int, name: str, identity: tuple[int, int]) -> None:
    if _entry_identity_at(directory_fd, name) == identity:
        os.unlink(name, dir_fd=directory_fd)


def _restore_replaced_segment(directory_fd: int, recovery_name: str, destination_name: str) -> None:
    if _entry_identity_at(directory_fd, recovery_name) is None:
        return
    if _entry_identity_at(directory_fd, destination_name) is not None:
        return
    try:
        os.link(
            recovery_name,
            destination_name,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
            follow_symlinks=False,
        )
    except FileExistsError:
        return
    os.unlink(recovery_name, dir_fd=directory_fd)


def _publish_segment_no_replace(
    directory_fd: int,
    temporary_name: str,
    temporary_identity: tuple[int, int],
    destination_name: str,
    expected_destination_identity: tuple[int, int] | None,
) -> None:
    if _entry_identity_at(directory_fd, temporary_name) != temporary_identity:
        raise RuntimeError("ASR segment staging entry changed before publication")

    recovery_name: str | None = None
    if expected_destination_identity is not None:
        if _entry_identity_at(directory_fd, destination_name) != expected_destination_identity:
            raise RuntimeError("ASR segment destination changed concurrently; refusing to overwrite it")
        recovery_name = f".{destination_name}.replaced.{os.getpid()}.{time.time_ns()}"
        os.rename(
            destination_name,
            recovery_name,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
        )
        if _entry_identity_at(directory_fd, recovery_name) != expected_destination_identity:
            _restore_replaced_segment(directory_fd, recovery_name, destination_name)
            raise RuntimeError("ASR segment destination changed during quarantine")

    try:
        try:
            os.link(
                temporary_name,
                destination_name,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
                follow_symlinks=False,
            )
        except FileExistsError as exc:
            raise RuntimeError("ASR segment destination appeared concurrently; refusing to overwrite it") from exc
        published_identity = _entry_identity_at(directory_fd, destination_name)
        if published_identity != temporary_identity:
            raise RuntimeError("ASR segment publication identity mismatch")
        if _entry_identity_at(directory_fd, temporary_name) != temporary_identity:
            _unlink_entry_if_identity(directory_fd, destination_name, temporary_identity)
            raise RuntimeError("ASR segment staging entry changed during publication")
        os.fsync(directory_fd)
    except BaseException:
        if recovery_name is not None:
            _restore_replaced_segment(directory_fd, recovery_name, destination_name)
        raise
    if recovery_name is not None and expected_destination_identity is not None:
        _unlink_entry_if_identity(directory_fd, recovery_name, expected_destination_identity)


def _write_audio_segment_atomic_at(
    ffmpeg: str,
    source_fd: int,
    directory_fd: int,
    destination: Path,
    start: float,
    duration: float,
    expected_destination_identity: tuple[int, int] | None,
) -> tuple[int, int]:
    temporary_name = f".{destination.name}.tmp.{os.getpid()}.{time.time_ns()}"
    temporary_fd = os.open(
        temporary_name,
        os.O_RDWR | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
        dir_fd=directory_fd,
    )
    temporary_identity = _file_identity(os.fstat(temporary_fd))
    try:
        subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-ss",
                f"{start:.3f}",
                "-t",
                f"{max(0.1, duration):.3f}",
                "-i",
                f"/dev/fd/{source_fd}",
                "-vn",
                "-c:a",
                "copy",
                "-movflags",
                "+frag_keyframe+empty_moov",
                "-f",
                "ipod",
                "pipe:1",
            ],
            check=True,
            stdout=temporary_fd,
            stderr=subprocess.PIPE,
            pass_fds=(source_fd,),
        )
        os.fsync(temporary_fd)
        produced = os.fstat(temporary_fd)
        if not stat.S_ISREG(produced.st_mode) or produced.st_size == 0:
            raise RuntimeError(f"ffmpeg produced an unusable ASR segment: {destination}")
        if (_duration_for_open_audio(temporary_fd) or 0) <= 0:
            raise RuntimeError(f"ffmpeg produced an unusable ASR segment: {destination}")
        if _entry_identity_at(directory_fd, temporary_name) != temporary_identity:
            raise RuntimeError("ASR segment staging entry changed while ffmpeg was running")
        _publish_segment_no_replace(
            directory_fd,
            temporary_name,
            temporary_identity,
            destination.name,
            expected_destination_identity,
        )
        return temporary_identity
    finally:
        os.close(temporary_fd)
        _unlink_entry_if_identity(directory_fd, temporary_name, temporary_identity)


def write_audio_segment_atomic(ffmpeg: str, source: Path, destination: Path, start: float, duration: float) -> None:
    source_directory_fd = _open_directory_path_nofollow(source.parent)
    destination_directory_fd = -1
    source_fd = -1
    try:
        destination_directory_fd = _open_or_create_directory_path_nofollow(destination.parent)
        source_fd = _open_regular_file_at(source_directory_fd, source.name, source)
        expected_identity, _ = _segment_state_at(destination_directory_fd, destination.name, destination)
        _write_audio_segment_atomic_at(
            ffmpeg,
            source_fd,
            destination_directory_fd,
            destination,
            start,
            duration,
            expected_identity,
        )
    finally:
        if source_fd >= 0:
            os.close(source_fd)
        if destination_directory_fd >= 0:
            os.close(destination_directory_fd)
        os.close(source_directory_fd)


def _verify_segment_directory_binding(
    day_fd: int,
    segment_root_fd: int,
    audio_segment_fd: int,
    audio_stem: str,
) -> None:
    root_identity = _entry_identity_at(day_fd, ".asr_segments")
    if root_identity != _file_identity(os.fstat(segment_root_fd)):
        raise ValueError("ASR .asr_segments directory changed while splitting audio")
    audio_identity = _entry_identity_at(segment_root_fd, audio_stem)
    if audio_identity != _file_identity(os.fstat(audio_segment_fd)):
        raise ValueError("ASR per-audio segment directory changed while splitting audio")


def _verify_segment_file_identity(path: Path, expected_identity: tuple[int, int]) -> None:
    directory_fd = _open_directory_path_nofollow(path.parent)
    descriptor = -1
    try:
        descriptor = _open_regular_file_at(directory_fd, path.name, path)
        if _file_identity(os.fstat(descriptor)) != expected_identity:
            raise RuntimeError(f"ASR segment changed before transcription: {path}")
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        os.close(directory_fd)


def split_audio_for_asr(path: Path, segment_seconds: int) -> list[AudioSegment]:
    duration = audio_duration_seconds(path)
    if duration is None or duration <= segment_seconds:
        return [AudioSegment(path, path, None, 0.0, duration)]

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return [AudioSegment(path, path, None, 0.0, duration)]

    output_dir = segment_dir_for_audio(path)
    day_fd = _open_directory_path_nofollow(path.parent)
    segment_root_fd = -1
    audio_segment_fd = -1
    source_fd = -1
    try:
        source_fd = _open_regular_file_at(day_fd, path.name, path)
        segment_root_fd = _open_or_create_directory_at(day_fd, ".asr_segments")
        audio_segment_fd = _open_or_create_directory_at(segment_root_fd, path.stem)
        _verify_segment_directory_binding(day_fd, segment_root_fd, audio_segment_fd, path.stem)
        count = max(1, math.ceil(duration / segment_seconds))
        segments: list[AudioSegment] = []
        for index in range(count):
            start = float(index * segment_seconds)
            end = min(duration, float((index + 1) * segment_seconds))
            output = output_dir / f"{path.stem}.part{index:04d}.m4a"
            identity, usable = _segment_state_at(audio_segment_fd, output.name, output)
            if not usable:
                identity = _write_audio_segment_atomic_at(
                    ffmpeg,
                    source_fd,
                    audio_segment_fd,
                    output,
                    start,
                    end - start,
                    identity,
                )
            _verify_segment_directory_binding(day_fd, segment_root_fd, audio_segment_fd, path.stem)
            final_identity, final_usable = _segment_state_at(audio_segment_fd, output.name, output)
            if final_identity != identity or not final_usable:
                raise RuntimeError(f"ASR segment changed after publication: {output}")
            segments.append(AudioSegment(output, path, index, start, end, final_identity))
        _verify_segment_directory_binding(day_fd, segment_root_fd, audio_segment_fd, path.stem)
        return segments
    finally:
        if source_fd >= 0:
            os.close(source_fd)
        if audio_segment_fd >= 0:
            os.close(audio_segment_fd)
        if segment_root_fd >= 0:
            os.close(segment_root_fd)
        os.close(day_fd)


def _atomic_output_descriptor(
    directory_fd: int,
    name: str,
) -> tuple[str, int, tuple[int, int], tuple[int, int] | None]:
    try:
        existing = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        existing = None
    if existing is not None and not stat.S_ISREG(existing.st_mode):
        kind = "symlink" if stat.S_ISLNK(existing.st_mode) else "non-regular"
        raise ValueError(f"refusing {kind} ASR output: {name}")
    expected_destination_identity = _file_identity(existing) if existing is not None else None
    temporary_name = f".{name}.tmp.{os.getpid()}.{time.time_ns()}"
    descriptor = os.open(
        temporary_name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
        dir_fd=directory_fd,
    )
    temporary_stat = os.fstat(descriptor)
    if not stat.S_ISREG(temporary_stat.st_mode):
        os.close(descriptor)
        raise RuntimeError(f"ASR output staging file is not regular: {temporary_name}")
    return temporary_name, descriptor, _file_identity(temporary_stat), expected_destination_identity


def _publish_atomic_output(
    directory_fd: int,
    temporary_name: str,
    temporary_identity: tuple[int, int],
    name: str,
    expected_destination_identity: tuple[int, int] | None,
) -> None:
    if _entry_identity_at(directory_fd, temporary_name) != temporary_identity:
        raise RuntimeError(f"ASR output staging entry changed before publication: {temporary_name}")

    recovery_name: str | None = None
    if expected_destination_identity is not None:
        if _entry_identity_at(directory_fd, name) != expected_destination_identity:
            raise RuntimeError(f"ASR output changed concurrently; refusing to overwrite it: {name}")
        recovery_name = f".{name}.replaced.{os.getpid()}.{time.time_ns()}"
        os.rename(
            name,
            recovery_name,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
        )
        if _entry_identity_at(directory_fd, recovery_name) != expected_destination_identity:
            _restore_replaced_segment(directory_fd, recovery_name, name)
            raise RuntimeError(f"ASR output changed during quarantine: {name}")

    try:
        try:
            os.link(
                temporary_name,
                name,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
                follow_symlinks=False,
            )
        except FileExistsError as exc:
            raise RuntimeError(
                f"ASR output appeared concurrently; refusing to overwrite it: {name}"
            ) from exc
        if _entry_identity_at(directory_fd, name) != temporary_identity:
            raise RuntimeError(f"ASR output publication identity mismatch: {name}")
        if _entry_identity_at(directory_fd, temporary_name) != temporary_identity:
            raise RuntimeError(f"ASR output staging entry changed during publication: {temporary_name}")
        os.fsync(directory_fd)
    except BaseException:
        if recovery_name is not None:
            _restore_replaced_segment(directory_fd, recovery_name, name)
        raise
    if recovery_name is not None and expected_destination_identity is not None:
        _unlink_entry_if_identity(directory_fd, recovery_name, expected_destination_identity)


def write_transcript(rows: list[dict[str, str]], output: Path, directory_fd: int | None = None) -> None:
    if directory_fd is None:
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=["speaker", "content"], extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({"speaker": row.get("speaker", ""), "content": row.get("content", "")})
        return
    (
        temporary_name,
        descriptor,
        temporary_identity,
        expected_destination_identity,
    ) = _atomic_output_descriptor(directory_fd, output.name)
    try:
        with os.fdopen(descriptor, "w", newline="", encoding="utf-8", closefd=True) as handle:
            descriptor = -1
            writer = csv.DictWriter(handle, fieldnames=["speaker", "content"], extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({"speaker": row.get("speaker", ""), "content": row.get("content", "")})
            handle.flush()
            os.fsync(handle.fileno())
        _publish_atomic_output(
            directory_fd,
            temporary_name,
            temporary_identity,
            output.name,
            expected_destination_identity,
        )
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        _unlink_entry_if_identity(directory_fd, temporary_name, temporary_identity)


def write_transcript_metadata(
    metadata: dict[str, object],
    output: Path,
    directory_fd: int | None = None,
) -> None:
    content = json.dumps(metadata, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if directory_fd is None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(content, encoding="utf-8")
        return
    (
        temporary_name,
        descriptor,
        temporary_identity,
        expected_destination_identity,
    ) = _atomic_output_descriptor(directory_fd, output.name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", closefd=True) as handle:
            descriptor = -1
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        _publish_atomic_output(
            directory_fd,
            temporary_name,
            temporary_identity,
            output.name,
            expected_destination_identity,
        )
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        _unlink_entry_if_identity(directory_fd, temporary_name, temporary_identity)


def _write_mlx_outputs(
    data_dir: Path,
    day: str,
    files: list[Path],
    rows: list[dict[str, str]],
    row_metadata: list[dict[str, object]],
    language_mode: str,
    status: str,
    segment_seconds: int,
    directory_fd: int | None = None,
) -> dict[str, object]:
    output = transcript_path(data_dir, day)
    metadata_output = transcript_meta_path(data_dir, day)
    write_transcript(rows, output, directory_fd=directory_fd)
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
    write_transcript_metadata(metadata, metadata_output, directory_fd=directory_fd)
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


def _metadata_audio_names(rows: list[dict[str, object]]) -> set[str]:
    return {Path(str(row.get("audio_file", ""))).name for row in rows if str(row.get("audio_file", "")).strip()}


def _load_mlx_partial_outputs(
    data_dir: Path,
    day: str,
    files: list[Path],
    language_mode: str,
    segment_seconds: int,
) -> tuple[list[dict[str, str]], list[dict[str, object]], set[tuple[str, int]]]:
    metadata_path = transcript_meta_path(data_dir, day)
    if not metadata_path.exists():
        return [], [], set()
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [], [], set()
    if not isinstance(metadata, dict):
        return [], [], set()
    if metadata.get("status") != "partial":
        return [], [], set()
    if metadata.get("engine") != "mlx" or metadata.get("model") != QWEN_ASR_MODEL:
        return [], [], set()
    if metadata.get("language_mode") != language_mode or metadata.get("segment_seconds") != segment_seconds:
        return [], [], set()
    raw_rows = metadata.get("rows")
    if not isinstance(raw_rows, list):
        return [], [], set()

    row_metadata = [dict(row) for row in raw_rows if isinstance(row, dict)]
    if _metadata_audio_names(row_metadata) - {path.name for path in files}:
        return [], [], set()

    rows: list[dict[str, str]] = []
    completed_segments: set[tuple[str, int]] = set()
    for row_index, row in enumerate(row_metadata):
        content = str(row.get("content", "")).strip()
        if content:
            rows.append({"speaker": "", "content": content})
        row["row_index"] = row_index
        segment_index = row.get("segment_index")
        if isinstance(segment_index, int):
            completed_segments.add((Path(str(row.get("audio_file", ""))).name, segment_index))
    return rows, row_metadata, completed_segments


def run_mock_asr(
    data_dir: Path,
    day: str,
    mock_text: str | None = None,
    language: str | None = "auto",
    directory_fd: int | None = None,
) -> dict[str, object]:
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
    write_transcript(rows, output, directory_fd=directory_fd)
    metadata = {
        "day": day,
        "engine": "mock",
        "model": None,
        "language_mode": language_mode,
        "detected_languages": detected_languages(row_metadata),
        "audio_files": [str(path) for path in files],
        "rows": row_metadata,
    }
    write_transcript_metadata(metadata, metadata_output, directory_fd=directory_fd)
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


def run_mlx_asr(
    data_dir: Path,
    day: str,
    language: str | None = "auto",
    directory_fd: int | None = None,
) -> dict[str, object]:
    try:
        mlx_qwen3_asr = importlib.import_module("mlx_qwen3_asr")
    except ImportError as exc:
        raise RuntimeError("mlx engine requires mlx-qwen3-asr to be installed in this environment") from exc

    language_mode = normalize_language_mode(language)
    forced_language = forced_language_from_mode(language_mode)
    files = audio_files_for_day(data_dir, day)
    segment_seconds = mlx_segment_seconds()
    rows, row_metadata, completed_segments = _load_mlx_partial_outputs(data_dir, day, files, language_mode, segment_seconds)
    segment_count = 0
    resumed_segment_count = 0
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
            if segment.segment_index is not None and (path.name, segment.segment_index) in completed_segments:
                resumed_segment_count += 1
                continue
            if segment.file_identity is not None:
                _verify_segment_file_identity(segment.audio_path, segment.file_identity)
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
            _write_mlx_outputs(
                data_dir,
                day,
                files,
                rows,
                row_metadata,
                language_mode,
                "partial",
                segment_seconds,
                directory_fd=directory_fd,
            )
    output_summary = _write_mlx_outputs(
        data_dir,
        day,
        files,
        rows,
        row_metadata,
        language_mode,
        "complete",
        segment_seconds,
        directory_fd=directory_fd,
    )
    return {
        "command": "asr",
        "engine": "mlx",
        "model": QWEN_ASR_MODEL,
        "day": day,
        "audio_count": len(files),
        "segment_count": segment_count,
        "resumed_segment_count": resumed_segment_count,
        "row_count": len(rows),
        "output_path": output_summary["output_path"],
        "metadata_path": output_summary["metadata_path"],
        "output_dir": output_summary["output_dir"],
        "language_mode": language_mode,
        "detected_languages": output_summary["detected_languages"],
        "user_note": "The first real transcription can take a little while because the local speech model may need to download or warm up.",
    }


def run_asr(data_dir: Path, day: str, engine: str = "mock", mock_text: str | None = None, language: str | None = "auto") -> dict[str, object]:
    validate_day(day)
    runners: dict[str, Callable[[int], dict[str, object]]] = {
        "mock": lambda directory_fd: run_mock_asr(
            data_dir,
            day,
            mock_text=mock_text,
            language=language,
            directory_fd=directory_fd,
        ),
        "mlx": lambda directory_fd: run_mlx_asr(
            data_dir,
            day,
            language=language,
            directory_fd=directory_fd,
        ),
    }
    runner = runners.get(engine)
    if runner is None:
        raise ValueError(f"unsupported ASR engine: {engine}")
    with sync_lock(data_dir):
        with open_safe_day_directory(data_dir, day, create=True) as (directory, directory_fd):
            symlinks = [path for path in directory.rglob("*") if path.is_symlink()]
            if symlinks:
                raise ValueError(f"refusing ASR day containing symlinks: {symlinks[0]}")
            return runner(directory_fd)

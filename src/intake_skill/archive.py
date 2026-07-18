from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .sync import (
    discover_voice_memos,
    is_atomic_temporary_name,
    open_safe_day_directory,
    recording_day,
    safe_day_directory,
    sync_lock,
)
from .util import validate_day


DEFAULT_ARCHIVE_DIR = "~/Library/Mobile Documents/com~apple~CloudDocs/IntakeSkillArchive/"
DEFAULT_HOT_DAYS = 30
DEFAULT_CLOUD_DAYS = 365
ARCHIVE_MANIFEST = "archive_manifest.json"
ASR_SEGMENTS_DIR = ".asr_segments"
SYNC_MANIFEST = "sync_manifest.json"
SYNC_COMPLETE_STATUSES = {"complete", "synced", "copied", "converted", "verified", "success", "skip", "skipped"}
RETENTION_QUARANTINE_PREFIX = ".intake_delete."


def expand_archive_dir(value: str | Path | None = None) -> Path:
    return Path(value or DEFAULT_ARCHIVE_DIR).expanduser().resolve()


def archive_day_dir(archive_dir: Path, day: str) -> Path:
    return archive_dir / day


def archive_manifest_path(archive_dir: Path, day: str) -> Path:
    return archive_day_dir(archive_dir, day) / ARCHIVE_MANIFEST


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _iso_now(now: datetime | None = None) -> str:
    return (now or datetime.now()).isoformat(timespec="seconds")


def _valid_day(value: str) -> bool:
    if len(value) != 8 or not value.isdigit():
        return False
    try:
        _ = datetime.strptime(value, "%Y%m%d")
    except ValueError:
        return False
    return True


def _day_date(value: str) -> date:
    return datetime.strptime(value, "%Y%m%d").date()


def _older_than(day: str, days: int, now: datetime | None = None) -> bool:
    current = (now or datetime.now()).date()
    return _day_date(day) < current - timedelta(days=days)


def _source_files_for_archive(source_day_dir: Path) -> list[Path]:
    if not source_day_dir.exists():
        return []
    return sorted(
        path
        for path in source_day_dir.rglob("*")
        if (
            path.is_file()
            and ASR_SEGMENTS_DIR not in path.relative_to(source_day_dir).parts
            and not any(is_atomic_temporary_name(part) for part in path.relative_to(source_day_dir).parts)
            and not any(
                part.startswith(RETENTION_QUARANTINE_PREFIX)
                for part in path.relative_to(source_day_dir).parts
            )
        )
    )


def _source_working_files(source_day_dir: Path) -> list[Path]:
    if not source_day_dir.exists():
        return []
    return sorted(
        path
        for path in source_day_dir.rglob("*")
        if path.is_file()
        and (
            any(is_atomic_temporary_name(part) for part in path.relative_to(source_day_dir).parts)
            or any(
                part.startswith(RETENTION_QUARANTINE_PREFIX)
                for part in path.relative_to(source_day_dir).parts
            )
        )
    )


def _audio_files_for_archive(source_day_dir: Path) -> list[Path]:
    if not source_day_dir.exists():
        return []
    return sorted(path for path in source_day_dir.glob("*.m4a") if path.is_file())


def _manifest_file_entry(source: Path, destination: Path, relative_path: str, checksum: str | None = None) -> dict[str, object]:
    return {
        "relative_path": relative_path,
        "source_path": str(source),
        "destination_path": str(destination),
        "bytes": source.stat().st_size,
        "sha256": checksum or sha256_file(source),
    }


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp.{os.getpid()}.{time.time_ns()}")
    try:
        temporary.write_text(
            json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _open_relative_directory(root_fd: int, parts: tuple[str, ...], create: bool) -> int:
    descriptor = os.dup(root_fd)
    try:
        for part in parts:
            if part in {"", ".", ".."} or "/" in part:
                raise ValueError(f"unsafe archive relative directory: {part}")
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
            flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
            child = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        return descriptor
    except BaseException:
        os.close(descriptor)
        raise


def _restore_regular_file_at(directory_fd: int, recovery_name: str, name: str) -> bool:
    try:
        os.link(
            recovery_name,
            name,
            src_dir_fd=directory_fd,
            dst_dir_fd=directory_fd,
            follow_symlinks=False,
        )
    except FileExistsError:
        return False
    os.unlink(recovery_name, dir_fd=directory_fd)
    return True


def _publish_temporary_at(
    directory_fd: int,
    temporary_name: str,
    name: str,
    expected_destination_hash: str | None,
) -> None:
    recovery_name: str | None = None
    try:
        if expected_destination_hash:
            try:
                recovery_name = _quarantine_entry_at(directory_fd, name)
            except FileNotFoundError as exc:
                raise RuntimeError(f"archive destination changed before replacement: {name}") from exc
            if _sha256_file_at(directory_fd, recovery_name) != expected_destination_hash:
                _restore_regular_file_at(directory_fd, recovery_name, name)
                recovery_name = None
                raise RuntimeError(f"archive destination changed before replacement: {name}")
        try:
            os.link(
                temporary_name,
                name,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
                follow_symlinks=False,
            )
        except FileExistsError as exc:
            if recovery_name is not None and _restore_regular_file_at(
                directory_fd,
                recovery_name,
                name,
            ):
                recovery_name = None
            raise RuntimeError(f"archive destination appeared before publication: {name}") from exc
        if recovery_name is not None:
            os.unlink(recovery_name, dir_fd=directory_fd)
            recovery_name = None
        os.fsync(directory_fd)
    except BaseException:
        if recovery_name is not None:
            _restore_regular_file_at(directory_fd, recovery_name, name)
        raise


def _write_json_at(
    directory_fd: int,
    name: str,
    payload: dict[str, object],
    expected_destination_hash: str | None = None,
) -> None:
    encoded = (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    temporary_name = f".{name}.tmp.{os.getpid()}.{time.time_ns()}"
    temporary_fd: int | None = None
    try:
        temporary_fd = os.open(
            temporary_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=directory_fd,
        )
        with os.fdopen(temporary_fd, "wb", closefd=True) as handle:
            temporary_fd = None
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        _publish_temporary_at(
            directory_fd,
            temporary_name,
            name,
            expected_destination_hash,
        )
    finally:
        if temporary_fd is not None:
            os.close(temporary_fd)
        try:
            os.unlink(temporary_name, dir_fd=directory_fd)
        except FileNotFoundError:
            pass


def _copy_file_atomic(
    source: Path,
    destination_day_fd: int,
    relative_value: str,
    expected_hash: str,
    expected_destination_hash: str | None = None,
) -> None:
    relative = Path(relative_value)
    if relative.is_absolute() or not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError(f"unsafe archive relative path: {relative_value}")
    parent_fd = _open_relative_directory(destination_day_fd, relative.parent.parts, create=True)
    temporary_name = f".{relative.name}.tmp.{os.getpid()}.{time.time_ns()}"
    temporary_fd: int | None = None
    digest = hashlib.sha256()
    try:
        temporary_fd = os.open(
            temporary_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=parent_fd,
        )
        with source.open("rb") as source_handle, os.fdopen(temporary_fd, "wb", closefd=True) as destination_handle:
            temporary_fd = None
            for chunk in iter(lambda: source_handle.read(1024 * 1024), b""):
                digest.update(chunk)
                destination_handle.write(chunk)
            destination_handle.flush()
            os.fsync(destination_handle.fileno())
        if digest.hexdigest() != expected_hash:
            raise ValueError(f"archive verification failed after copy: {relative_value}")
        _publish_temporary_at(
            parent_fd,
            temporary_name,
            relative.name,
            expected_destination_hash,
        )
    finally:
        if temporary_fd is not None:
            os.close(temporary_fd)
        try:
            try:
                os.unlink(temporary_name, dir_fd=parent_fd)
            except FileNotFoundError:
                pass
        finally:
            os.close(parent_fd)


def _sha256_file_at(directory_fd: int, name: str) -> str:
    descriptor = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory_fd)
    digest = hashlib.sha256()
    try:
        item_stat = os.fstat(descriptor)
        if not stat.S_ISREG(item_stat.st_mode):
            raise ValueError(f"retention candidate is not a regular file: {name}")
        with os.fdopen(descriptor, "rb", closefd=True) as handle:
            descriptor = -1
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    return digest.hexdigest()


def read_archive_manifest(archive_dir: Path, day: str) -> dict[str, object] | None:
    path = archive_manifest_path(archive_dir, day)
    if not path.exists():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"archive manifest is not a JSON object: {path}")
    return dict(payload)


def _archive_working_dirs(day_dir: Path) -> list[Path]:
    if not day_dir.exists():
        return []
    return sorted(
        (
            path
            for path in day_dir.rglob(ASR_SEGMENTS_DIR)
            if path.is_dir() or path.is_symlink()
        ),
        key=lambda path: len(path.parts),
        reverse=True,
    )


def _remove_entry_at(
    parent_fd: int,
    name: str,
    expected_identity: tuple[int, int] | None = None,
) -> None:
    quarantine = _quarantine_entry_at(parent_fd, name)
    try:
        quarantined_stat = os.stat(quarantine, dir_fd=parent_fd, follow_symlinks=False)
        actual_identity = (quarantined_stat.st_dev, quarantined_stat.st_ino)
        if expected_identity is not None and actual_identity != expected_identity:
            restored = _restore_quarantined_entry(parent_fd, quarantine, name)
            retained = name if restored else quarantine
            raise RuntimeError(
                f"retention candidate changed before deletion; replacement retained as {retained}"
            )
        _purge_entry_at(parent_fd, quarantine)
    except Exception as exc:
        try:
            os.stat(quarantine, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError:
            raise
        restored = _restore_quarantined_entry(parent_fd, quarantine, name)
        retained = name if restored else quarantine
        if isinstance(exc, RuntimeError) and str(exc).startswith("retention candidate changed"):
            raise
        raise RuntimeError(
            f"retention purge failed; remaining data retained as {retained}: {exc}"
        ) from exc


def _quarantine_entry_at(parent_fd: int, name: str) -> str:
    quarantine = f"{RETENTION_QUARANTINE_PREFIX}{os.getpid()}.{time.time_ns()}"
    os.rename(name, quarantine, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
    return quarantine


def _restore_quarantined_entry(parent_fd: int, quarantine: str, name: str) -> bool:
    try:
        quarantined_stat = os.stat(quarantine, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(quarantined_stat.st_mode):
        return False
    try:
        os.link(
            quarantine,
            name,
            src_dir_fd=parent_fd,
            dst_dir_fd=parent_fd,
            follow_symlinks=False,
        )
    except FileExistsError:
        return False
    try:
        os.unlink(quarantine, dir_fd=parent_fd)
    except FileNotFoundError:
        pass
    return True


def _purge_entry_at(parent_fd: int, name: str) -> None:
    item_stat = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    if stat.S_ISDIR(item_stat.st_mode):
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        child_fd = os.open(name, flags, dir_fd=parent_fd)
        try:
            for child_name in os.listdir(child_fd):
                _purge_entry_at(child_fd, child_name)
        finally:
            os.close(child_fd)
        os.rmdir(name, dir_fd=parent_fd)
    else:
        os.unlink(name, dir_fd=parent_fd)


def _remove_archive_working_at(day_fd: int, day_dir: Path) -> tuple[list[Path], list[Path]]:
    removed_dirs: list[Path] = []
    removed_files: list[Path] = []

    def walk(directory_fd: int, relative_parts: tuple[str, ...]) -> None:
        for name in sorted(os.listdir(directory_fd)):
            try:
                item_stat = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            relative = Path(*relative_parts, name)
            if name == ASR_SEGMENTS_DIR:
                _remove_entry_at(directory_fd, name)
                removed_dirs.append(day_dir / relative)
            elif is_atomic_temporary_name(name) and not stat.S_ISDIR(item_stat.st_mode):
                os.unlink(name, dir_fd=directory_fd)
                removed_files.append(day_dir / relative)
            elif stat.S_ISDIR(item_stat.st_mode):
                flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
                child_fd = os.open(name, flags, dir_fd=directory_fd)
                try:
                    walk(child_fd, (*relative_parts, name))
                finally:
                    os.close(child_fd)

    walk(day_fd, ())
    return removed_dirs, removed_files


def archive_verified(archive_dir: Path, day: str) -> bool:
    try:
        day_dir = safe_day_directory(archive_dir, day, create=False)
        if not day_dir.is_dir() or day_dir.is_symlink():
            return False
        if _archive_working_dirs(day_dir):
            return False
        manifest = read_archive_manifest(archive_dir, day)
        if not manifest or manifest.get("status") != "verified" or str(manifest.get("day")) != day:
            return False
        files = manifest.get("files", [])
        if not isinstance(files, list):
            return False
        seen_relative_paths: set[str] = set()
        audio_entries = 0
        for item in files:
            if not isinstance(item, dict):
                return False
            relative_value = item.get("relative_path")
            if not isinstance(relative_value, str) or not relative_value:
                return False
            relative_path = Path(relative_value)
            if (
                relative_path.is_absolute()
                or not relative_path.parts
                or any(part in {"", ".", "..", ASR_SEGMENTS_DIR} for part in relative_path.parts)
                or any(is_atomic_temporary_name(part) for part in relative_path.parts)
                or relative_value in seen_relative_paths
            ):
                return False
            seen_relative_paths.add(relative_value)
            destination_value = item.get("destination_path")
            if not isinstance(destination_value, str) or not destination_value:
                return False
            destination = Path(destination_value)
            expected_destination = day_dir / relative_path
            if destination != expected_destination or destination.is_symlink() or not destination.is_file():
                return False
            parent = destination.parent
            while parent != day_dir:
                if parent.is_symlink() or parent == parent.parent:
                    return False
                parent = parent.parent
            expected_hash = str(item.get("sha256", ""))
            if not expected_hash:
                return False
            if sha256_file(destination) != expected_hash:
                return False
            if relative_path.suffix.lower() == ".m4a":
                audio_entries += 1
        expected_files = {*seen_relative_paths, ARCHIVE_MANIFEST}
        expected_dirs: set[str] = set()
        for relative_value in seen_relative_paths:
            parent = Path(relative_value).parent
            while parent != Path("."):
                expected_dirs.add(parent.as_posix())
                parent = parent.parent
        actual_files: set[str] = set()
        actual_dirs: set[str] = set()
        for path in day_dir.rglob("*"):
            if path.is_symlink():
                return False
            relative = path.relative_to(day_dir).as_posix()
            if any(is_atomic_temporary_name(part) for part in path.relative_to(day_dir).parts):
                return False
            if path.is_file():
                actual_files.add(relative)
            elif path.is_dir():
                actual_dirs.add(relative)
            else:
                return False
        if actual_files != expected_files or actual_dirs != expected_dirs:
            return False
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    return audio_entries > 0


def _archive_day_locked(
    data_dir: Path,
    day: str,
    archive_dir: Path,
    dry_run: bool = False,
    now: datetime | None = None,
    require_archive_parent: bool = False,
) -> dict[str, object]:
    validate_day(day)
    source_day_dir = safe_day_directory(data_dir, day, create=False)
    destination_day_dir = safe_day_directory(archive_dir, day, create=False)
    manifest_path = archive_manifest_path(archive_dir, day)
    source_symlinks = [path for path in source_day_dir.rglob("*") if path.is_symlink()] if source_day_dir.exists() else []
    if source_symlinks:
        raise ValueError(f"refusing to archive a day containing symlinks: {source_symlinks[0]}")
    destination_symlinks = (
        [path for path in destination_day_dir.rglob("*") if path.is_symlink()]
        if destination_day_dir.exists()
        else []
    )
    if destination_symlinks:
        raise ValueError(f"refusing archive destination containing symlinks: {destination_symlinks[0]}")
    audio_files = _audio_files_for_archive(source_day_dir)
    source_files = _source_files_for_archive(source_day_dir)
    source_working_files = _source_working_files(source_day_dir)
    if not source_day_dir.exists() or not audio_files:
        return {
            "command": "archive-day",
            "status": "skipped",
            "reason": "no audio files for day",
            "day": day,
            "dry_run": dry_run,
            "source_dir": str(source_day_dir),
            "archive_dir": str(destination_day_dir),
            "audio_count": 0,
            "file_count": 0,
            "total_bytes": 0,
            "working_files_excluded": [str(path) for path in source_working_files],
        }
    if require_archive_parent and not archive_dir.parent.exists():
        raise FileNotFoundError(f"iCloud Drive archive parent is unavailable: {archive_dir.parent}")
    manifest_destination_sha256_before = (
        sha256_file(manifest_path)
        if manifest_path.is_file() and not manifest_path.is_symlink()
        else ""
    )

    items: list[dict[str, object]] = []
    total_bytes = 0
    for source in source_files:
        relative_path = source.relative_to(source_day_dir).as_posix()
        destination = destination_day_dir / relative_path
        checksum = sha256_file(source)
        total_bytes += source.stat().st_size
        action = "copy"
        destination_sha256_before = ""
        if destination.exists():
            if destination.is_symlink():
                raise ValueError(f"refusing symlink archive destination: {destination}")
            destination_hash = sha256_file(destination)
            destination_sha256_before = destination_hash
            if destination_hash != checksum:
                if relative_path == SYNC_MANIFEST:
                    action = "replace"
                else:
                    raise ValueError(f"archive destination exists with different sha256: {destination}")
            else:
                action = "skip"
        items.append(
            {
                **_manifest_file_entry(source, destination, relative_path, checksum=checksum),
                "action": action,
                "_destination_sha256_before": destination_sha256_before,
            }
        )

    summary: dict[str, object] = {
        "command": "archive-day",
        "status": "planned" if dry_run else "verified",
        "day": day,
        "dry_run": dry_run,
        "source_dir": str(source_day_dir),
        "archive_dir": str(destination_day_dir),
        "manifest_path": str(manifest_path),
        "audio_count": len(audio_files),
        "file_count": len(source_files),
        "total_bytes": total_bytes,
        "items": [
            {key: value for key, value in item.items() if not key.startswith("_")}
            for item in items
        ],
        "working_files_excluded": [str(path) for path in source_working_files],
    }
    if dry_run:
        return summary

    verified_at = _iso_now(now)
    manifest = {
        "manifest_version": 1,
        "status": "verified",
        "day": day,
        "source_dir": str(source_day_dir),
        "archive_dir": str(destination_day_dir),
        "created_at": _iso_now(now),
        "verified_at": verified_at,
        "total_bytes": total_bytes,
        "files": [
            {
                key: value
                for key, value in item.items()
                if key != "action" and not key.startswith("_")
            }
            for item in items
        ],
    }
    with open_safe_day_directory(archive_dir, day, create=True) as (opened_day_dir, destination_day_fd):
        destination_day_dir = opened_day_dir
        for item in sorted(items, key=lambda value: value["action"] == "replace"):
            if item["action"] == "skip":
                continue
            source = Path(str(item["source_path"]))
            _copy_file_atomic(
                source,
                destination_day_fd,
                str(item["relative_path"]),
                str(item["sha256"]),
                str(item["_destination_sha256_before"]) or None,
            )
        removed_working_dirs, removed_working_files = _remove_archive_working_at(
            destination_day_fd,
            destination_day_dir,
        )
        _write_json_at(
            destination_day_fd,
            ARCHIVE_MANIFEST,
            manifest,
            manifest_destination_sha256_before or None,
        )
    if not archive_verified(archive_dir, day):
        raise ValueError(f"archive verification failed after writing manifest: {destination_day_dir}")
    summary["verified_at"] = verified_at
    summary["working_dirs_removed"] = [str(path) for path in removed_working_dirs]
    summary["working_files_removed"] = [str(path) for path in removed_working_files]
    return summary


def archive_day(
    data_dir: Path,
    day: str,
    archive_dir: Path,
    dry_run: bool = False,
    now: datetime | None = None,
    require_archive_parent: bool = False,
) -> dict[str, object]:
    """Archive a stable snapshot; mutating archives serialize with sync/retention."""
    if dry_run:
        return _archive_day_locked(
            data_dir,
            day,
            archive_dir,
            dry_run=True,
            now=now,
            require_archive_parent=require_archive_parent,
        )
    with sync_lock(data_dir):
        return _archive_day_locked(
            data_dir,
            day,
            archive_dir,
            dry_run=False,
            now=now,
            require_archive_parent=require_archive_parent,
        )


def _verified_manifest_days(archive_dir: Path) -> set[str]:
    days: set[str] = set()
    if not archive_dir.exists():
        return days
    for manifest in sorted(archive_dir.glob(f"*/{ARCHIVE_MANIFEST}")):
        day = manifest.parent.name
        if not _valid_day(day):
            continue
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict) and payload.get("status") == "verified" and str(payload.get("day")) == day:
            days.add(day)
    return days


def _audio_matches_archive_entry(
    audio: Path,
    archive_entries: dict[str, dict[str, object]],
) -> bool:
    archived = archive_entries.get(audio.name)
    expected_hash = str(archived.get("sha256", "")) if archived else ""
    return bool(expected_hash and audio.is_file() and not audio.is_symlink() and sha256_file(audio) == expected_hash)


def _local_retention_candidates(
    data_dir: Path,
    archive_dir: Path,
    hot_days: int,
    now: datetime | None = None,
) -> tuple[
    list[Path],
    list[tuple[Path, tuple[int, int]]],
    list[dict[str, object]],
    list[dict[str, object]],
]:
    audio_prune: list[Path] = []
    working_prune: list[tuple[Path, tuple[int, int]]] = []
    audio_kept: list[dict[str, object]] = []
    working_kept: list[dict[str, object]] = []
    if not data_dir.exists():
        return audio_prune, working_prune, audio_kept, working_kept
    verified_days = _verified_manifest_days(archive_dir)
    for directory in sorted(
        path
        for path in data_dir.iterdir()
        if path.is_dir() and not path.is_symlink() and _valid_day(path.name)
    ):
        try:
            if safe_day_directory(data_dir, directory.name, create=False) != directory:
                continue
        except ValueError:
            continue
        day = directory.name
        audio_files = sorted(path for path in directory.glob("*.m4a") if path.is_file() and not path.is_symlink())
        segments_dir = directory / ASR_SEGMENTS_DIR
        segments_exists = segments_dir.is_dir() or segments_dir.is_symlink()
        if (not audio_files and not segments_exists) or not _older_than(day, hot_days, now=now):
            continue
        if day not in verified_days or not archive_verified(archive_dir, day):
            audio_kept.extend({"path": str(path), "day": day, "reason": "archive not verified"} for path in audio_files)
            if segments_exists:
                working_kept.append({"path": str(segments_dir), "day": day, "reason": "archive not verified"})
            continue
        archive_entries = _archive_file_entries(archive_dir, day)
        unproven_audio = False
        for audio in audio_files:
            if _audio_matches_archive_entry(audio, archive_entries):
                audio_prune.append(audio)
            else:
                unproven_audio = True
                audio_kept.append(
                    {
                        "path": str(audio),
                        "day": day,
                        "reason": "audio is not individually proven by the verified archive",
                    }
                )
        if segments_exists and not unproven_audio:
            segments_stat = os.stat(segments_dir, follow_symlinks=False)
            working_prune.append((segments_dir, (segments_stat.st_dev, segments_stat.st_ino)))
        elif segments_exists:
            working_kept.append(
                {
                    "path": str(segments_dir),
                    "day": day,
                    "reason": "working directory kept because some local audio is not archived",
                }
            )
    return audio_prune, working_prune, audio_kept, working_kept


def _cloud_archive_candidates(
    archive_dir: Path,
    cloud_days: int,
    now: datetime | None = None,
) -> list[tuple[Path, tuple[int, int]]]:
    if not archive_dir.exists():
        return []
    candidates: list[tuple[Path, tuple[int, int]]] = []
    for directory in sorted(
        path
        for path in archive_dir.iterdir()
        if path.is_dir() and not path.is_symlink() and _valid_day(path.name)
    ):
        manifest = directory / ARCHIVE_MANIFEST
        if not manifest.exists() or not _older_than(directory.name, cloud_days, now=now):
            continue
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if (
            isinstance(payload, dict)
            and payload.get("status") == "verified"
            and str(payload.get("day")) == directory.name
            and archive_verified(archive_dir, directory.name)
        ):
            directory_stat = os.stat(directory, follow_symlinks=False)
            candidates.append((directory, (directory_stat.st_dev, directory_stat.st_ino)))
    return candidates


def _archive_file_entries(archive_dir: Path, day: str) -> dict[str, dict[str, object]]:
    try:
        manifest = read_archive_manifest(archive_dir, day)
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    if not manifest:
        return {}
    files = manifest.get("files", [])
    if not isinstance(files, list):
        return {}
    entries: dict[str, dict[str, object]] = {}
    for item in files:
        if not isinstance(item, dict):
            continue
        relative_path = str(item.get("relative_path", ""))
        if relative_path:
            entries[relative_path] = item
    return entries


def _same_source_path(recorded_path: object, source: Path) -> bool:
    value = str(recorded_path or "")
    if not value:
        return False
    if value == str(source):
        return True
    try:
        return Path(value).expanduser().resolve() == source.expanduser().resolve()
    except OSError:
        return False


def _destination_relative_path(value: object, entries: dict[str, dict[str, object]]) -> str | None:
    raw = str(value or "")
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        relative = path.as_posix()
        if relative in entries:
            return relative
    name = path.name
    return name if name in entries else None


def _read_archived_sync_sources(
    archive_dir: Path,
    day: str,
    entries: dict[str, dict[str, object]],
) -> dict[str, object]:
    sync_entry = entries.get(SYNC_MANIFEST)
    sync_path = archive_day_dir(archive_dir, day) / SYNC_MANIFEST
    if not sync_entry or not sync_path.is_file():
        return {}
    expected_hash = str(sync_entry.get("sha256", ""))
    if not expected_hash or sha256_file(sync_path) != expected_hash:
        return {}
    try:
        payload = json.loads(sync_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    sources = payload.get("sources", {})
    return dict(sources) if isinstance(sources, dict) else {}


def _sync_manifest_archive_proof(
    source: Path,
    source_hash: str,
    entries: dict[str, dict[str, object]],
    sync_sources: dict[str, object],
) -> str | None:
    for raw_record in sync_sources.values():
        if not isinstance(raw_record, dict):
            continue
        status = str(raw_record.get("status", "")).lower()
        if status not in SYNC_COMPLETE_STATUSES:
            continue
        if not _same_source_path(raw_record.get("source_path"), source):
            continue
        if str(raw_record.get("source_sha256", "")) != source_hash:
            continue
        relative_path = _destination_relative_path(raw_record.get("destination"), entries)
        if relative_path is None:
            continue
        destination_hash = str(raw_record.get("destination_sha256", ""))
        archived_hash = str(entries[relative_path].get("sha256", ""))
        if destination_hash and destination_hash == archived_hash:
            return relative_path
    return None


def _legacy_m4a_archive_proof(
    source: Path,
    source_hash: str,
    entries: dict[str, dict[str, object]],
) -> str | None:
    if source.suffix.lower() != ".m4a":
        return None
    for relative_path, entry in sorted(entries.items()):
        path = Path(relative_path)
        if path.suffix.lower() != ".m4a" or ASR_SEGMENTS_DIR in path.parts:
            continue
        if str(entry.get("sha256", "")) == source_hash:
            return relative_path
    return None


def voice_memos_cleanup_candidates(source_dir: Path, archive_dir: Path, hot_days: int, now: datetime | None = None) -> list[dict[str, object]]:
    if not source_dir.exists():
        return []
    verified_days = {
        day
        for day in _verified_manifest_days(archive_dir)
        if archive_verified(archive_dir, day)
    }
    candidates: list[dict[str, object]] = []
    proof_cache: dict[str, tuple[dict[str, dict[str, object]], dict[str, object]]] = {}
    for source in discover_voice_memos(source_dir):
        day = recording_day(source)
        if day not in verified_days or not _older_than(day, hot_days, now=now):
            continue
        if day not in proof_cache:
            entries = _archive_file_entries(archive_dir, day)
            proof_cache[day] = (entries, _read_archived_sync_sources(archive_dir, day, entries))
        entries, sync_sources = proof_cache[day]
        source_hash = sha256_file(source)
        archived_destination = _sync_manifest_archive_proof(source, source_hash, entries, sync_sources)
        proof = "sync-manifest"
        if archived_destination is None:
            archived_destination = _legacy_m4a_archive_proof(source, source_hash, entries)
            proof = "content-hash"
        if archived_destination is None:
            continue
        candidates.append(
            {
                "source": str(source),
                "day": day,
                "bytes": source.stat().st_size,
                "source_sha256": source_hash,
                "archived_destination": archived_destination,
                "proof": proof,
                "reason": "per-recording archive proof verified and older than local hot retention; delete manually in Voice Memos after review",
            }
        )
    return candidates


def write_voice_memos_cleanup_candidates(logs_dir: Path, candidates: list[dict[str, object]], now: datetime | None = None) -> dict[str, str]:
    stamp = (now or datetime.now()).strftime("%Y%m%d")
    json_path = logs_dir / f"voice_memos_cleanup_candidates_{stamp}.json"
    md_path = logs_dir / f"voice_memos_cleanup_candidates_{stamp}.md"
    payload = {
        "created_at": _iso_now(now),
        "count": len(candidates),
        "candidates": candidates,
        "note": "Review and delete these recordings manually in Apple Voice Memos. Intake Skill does not delete Voice Memos source files.",
    }
    _write_json(json_path, payload)
    lines = [
        f"# Voice Memos Cleanup Candidates {stamp}",
        "",
        "Review these recordings in Apple Voice Memos and delete them manually only after confirming the archived Intake copy is sufficient.",
        "",
    ]
    if candidates:
        lines.extend(f"- `{item['source']}` ({item['day']}, {item['bytes']} bytes)" for item in candidates)
    else:
        lines.append("No candidates.")
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"json_path": str(json_path), "markdown_path": str(md_path)}


def run_retention(
    data_dir: Path,
    source_dir: Path,
    archive_dir: Path,
    logs_dir: Path,
    dry_run: bool,
    hot_days: int = DEFAULT_HOT_DAYS,
    cloud_days: int = DEFAULT_CLOUD_DAYS,
    now: datetime | None = None,
    write_cleanup_list: bool = True,
) -> dict[str, object]:
    if not archive_dir.exists():
        return {
            "command": "retention",
            "status": "warning",
            "reason": "archive directory is unavailable",
            "dry_run": dry_run,
            "archive_dir": str(archive_dir),
            "hot_days": hot_days,
            "cloud_days": cloud_days,
            "local_audio_pruned": [],
            "local_audio_kept": [],
            "working_dirs_pruned": [],
            "working_dirs_kept": [],
            "cloud_archives_pruned": [],
            "cloud_archives_kept": [],
            "voice_memos_cleanup_candidates": [],
        }

    with sync_lock(data_dir):
        local_prune, working_prune, local_kept, working_kept = _local_retention_candidates(
            data_dir,
            archive_dir,
            hot_days,
            now=now,
        )
        cloud_prune = _cloud_archive_candidates(archive_dir, cloud_days, now=now)
        cloud_prune_days = {path.name for path, _ in cloud_prune}
        source_candidates = [
            item
            for item in voice_memos_cleanup_candidates(source_dir, archive_dir, hot_days, now=now)
            if str(item.get("day")) not in cloud_prune_days
        ]
        outputs: dict[str, str] = {}
        if not dry_run and write_cleanup_list:
            outputs = write_voice_memos_cleanup_candidates(logs_dir, source_candidates, now=now)
        working_pruned_paths = [path for path, _ in working_prune]
        cloud_pruned_paths = [path for path, _ in cloud_prune]
        cloud_kept: list[dict[str, object]] = []
        if not dry_run:
            confirmed_working_prune: list[Path] = []
            for path, expected_identity in working_prune:
                day = path.parent.name
                try:
                    with open_safe_day_directory(data_dir, day, create=False) as (safe_parent, day_fd):
                        if path.parent != safe_parent or path.name != ASR_SEGMENTS_DIR:
                            raise ValueError("working path escaped its data day")
                        if not archive_verified(archive_dir, day):
                            raise ValueError("archive proof changed before working-file deletion")
                        _remove_entry_at(day_fd, path.name, expected_identity=expected_identity)
                        os.fsync(day_fd)
                    confirmed_working_prune.append(path)
                except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
                    working_kept.append(
                        {
                            "path": str(path),
                            "day": day,
                            "reason": f"working directory kept at deletion recheck: {exc}",
                        }
                    )
            working_pruned_paths = confirmed_working_prune

            confirmed_local_prune: list[Path] = []
            for path in local_prune:
                day = path.parent.name
                entries = _archive_file_entries(archive_dir, day)
                archived = entries.get(path.name)
                expected_hash = str(archived.get("sha256", "")) if archived else ""
                quarantine: str | None = None
                try:
                    with open_safe_day_directory(data_dir, day, create=False) as (safe_parent, day_fd):
                        if path.parent != safe_parent or not expected_hash:
                            raise ValueError("audio path or archive entry changed")
                        if not archive_verified(archive_dir, day):
                            raise ValueError("archive proof changed before deletion")
                        quarantine = _quarantine_entry_at(day_fd, path.name)
                        if _sha256_file_at(day_fd, quarantine) != expected_hash:
                            raise ValueError("audio hash changed before deletion")
                        if not archive_verified(archive_dir, day):
                            raise ValueError("archive proof changed before deletion")
                        _purge_entry_at(day_fd, quarantine)
                        quarantine = None
                        os.fsync(day_fd)
                        try:
                            os.stat(path.name, dir_fd=day_fd, follow_symlinks=False)
                        except FileNotFoundError:
                            confirmed_local_prune.append(path)
                        else:
                            local_kept.append(
                                {
                                    "path": str(path),
                                    "day": day,
                                    "reason": "a replacement audio file appeared during retention and was kept",
                                }
                            )
                except (FileNotFoundError, OSError, ValueError) as exc:
                    recovery_note = ""
                    if quarantine is not None:
                        try:
                            with open_safe_day_directory(data_dir, day, create=False) as (_, day_fd):
                                if _restore_quarantined_entry(day_fd, quarantine, path.name):
                                    recovery_note = "; original name restored"
                                else:
                                    recovery_note = f"; original retained as {quarantine}"
                                os.fsync(day_fd)
                        except (FileNotFoundError, OSError, ValueError):
                            recovery_note = f"; original may remain as {quarantine}"
                    local_kept.append(
                        {
                            "path": str(path),
                            "day": day,
                            "reason": f"audio kept at deletion recheck: {exc}{recovery_note}",
                        }
                    )
            local_prune = confirmed_local_prune

            confirmed_cloud_prune: list[Path] = []
            archive_root_fd = os.open(
                archive_dir.expanduser().resolve(),
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
            )
            try:
                for directory, expected_identity in cloud_prune:
                    if not archive_verified(archive_dir, directory.name):
                        continue
                    try:
                        item_stat = os.stat(directory.name, dir_fd=archive_root_fd, follow_symlinks=False)
                        if not stat.S_ISDIR(item_stat.st_mode):
                            continue
                        _remove_entry_at(
                            archive_root_fd,
                            directory.name,
                            expected_identity=expected_identity,
                        )
                        os.fsync(archive_root_fd)
                    except (FileNotFoundError, OSError, RuntimeError) as exc:
                        cloud_kept.append(
                            {
                                "path": str(directory),
                                "day": directory.name,
                                "reason": f"cloud archive kept at deletion recheck: {exc}",
                            }
                        )
                        continue
                    confirmed_cloud_prune.append(directory)
            finally:
                os.close(archive_root_fd)
            cloud_pruned_paths = confirmed_cloud_prune
    return {
        "command": "retention",
        "status": "applied" if not dry_run else "planned",
        "dry_run": dry_run,
        "archive_dir": str(archive_dir),
        "hot_days": hot_days,
        "cloud_days": cloud_days,
        "local_audio_pruned": [str(path) for path in local_prune],
        "local_audio_kept": local_kept,
        "working_dirs_pruned": [str(path) for path in working_pruned_paths],
        "working_dirs_kept": working_kept,
        "cloud_archives_pruned": [str(path) for path in cloud_pruned_paths],
        "cloud_archives_kept": cloud_kept,
        "voice_memos_cleanup_candidates": source_candidates,
        "candidate_outputs": outputs,
    }


def latest_cleanup_candidate_files(logs_dir: Path) -> dict[str, object]:
    json_files = sorted(logs_dir.glob("voice_memos_cleanup_candidates_*.json")) if logs_dir.exists() else []
    if not json_files:
        return {"exists": False, "count": 0, "json_path": None, "markdown_path": None}
    latest_json = json_files[-1]
    payload: dict[str, Any] = {}
    try:
        loaded = json.loads(latest_json.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            payload = loaded
    except (OSError, json.JSONDecodeError):
        payload = {}
    latest_md = latest_json.with_suffix(".md")
    return {
        "exists": True,
        "count": int(payload.get("count", 0) or 0),
        "json_path": str(latest_json),
        "markdown_path": str(latest_md) if latest_md.exists() else None,
    }


def archive_status(archive_dir: Path, logs_dir: Path, hot_days: int = DEFAULT_HOT_DAYS, cloud_days: int = DEFAULT_CLOUD_DAYS) -> dict[str, object]:
    verified_days = _verified_manifest_days(archive_dir)
    total_bytes = 0
    for day in verified_days:
        manifest = read_archive_manifest(archive_dir, day)
        if manifest:
            raw_total = manifest.get("total_bytes", 0)
            if isinstance(raw_total, int | float):
                total_bytes += int(raw_total)
    return {
        "root": str(archive_dir),
        "exists": archive_dir.exists(),
        "hot_days": hot_days,
        "cloud_days": cloud_days,
        "verified_days": len(verified_days),
        "latest_verified_day": max(verified_days) if verified_days else None,
        "total_bytes": total_bytes,
        "cleanup_candidates": latest_cleanup_candidate_files(logs_dir),
    }

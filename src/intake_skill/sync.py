from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator

from .util import audio_stream_duration_seconds, validate_day


SUPPORTED_EXTENSIONS = {".m4a", ".qta"}
VOICE_MEMO_STAMP = re.compile(r"^(?P<date>\d{8}) (?P<time>\d{6})-(?P<recording_id>[A-Za-z0-9-]+)$")
DEFAULT_VOICE_MEMOS_SOURCE_SUFFIX = "Library/Group Containers/group.com.apple.VoiceMemos.shared/Recordings"
VOICE_MEMOS_APP_PATH = Path("/System/Applications/VoiceMemos.app")
VOICE_MEMOS_REFRESH_WAIT_SECONDS = 15
SYNC_MANIFEST = "sync_manifest.json"
SYNC_LOCK = ".intake_sync.lock"
SYNC_STAGING_DIR = ".sync_staging"
SYNC_MANIFEST_VERSION = 1
SYNC_DESTINATION_NAME = re.compile(
    r"^(?P<day>\d{8})_(?:\d{4}|\d{6}|\d{6}_(?:[0-9a-f]{12}|[0-9a-f]{20}|[0-9a-f]{32}|[0-9a-f]{64}))_watch\.m4a$"
)


@dataclass(frozen=True)
class SyncItem:
    source: str
    destination: str
    action: str
    reason: str
    source_id: str = ""
    source_sha256: str = ""
    destination_sha256_before: str = ""


def voice_memos_permission_message(source_dir: Path) -> str:
    return (
        f"cannot read Voice Memos source directory: {source_dir}. "
        "Grant Full Disk Access or Files and Folders access to the app/terminal running Intake Skill, then rerun sync."
    )


def check_source_readable(source_dir: Path) -> dict[str, object]:
    if not source_dir.exists():
        return {"exists": False, "readable": False, "error": None}
    try:
        _ = next(iter(source_dir.iterdir()), None)
    except PermissionError as exc:
        return {"exists": True, "readable": False, "error": voice_memos_permission_message(source_dir)}
    return {"exists": True, "readable": True, "error": None}


def ensure_source_readable(source_dir: Path) -> None:
    status = check_source_readable(source_dir)
    if status["exists"] and not status["readable"]:
        raise PermissionError(str(status["error"]))


def is_default_voice_memos_source(source_dir: Path) -> bool:
    normalized = str(source_dir.expanduser().resolve())
    return normalized.endswith(DEFAULT_VOICE_MEMOS_SOURCE_SUFFIX)


def refresh_voice_memos_source(source_dir: Path, wait_seconds: int = VOICE_MEMOS_REFRESH_WAIT_SECONDS) -> dict[str, object]:
    if os.environ.get("INTAKE_DISABLE_VOICE_MEMOS_REFRESH") == "1":
        return {"command": "refresh-source", "status": "skipped", "reason": "disabled by INTAKE_DISABLE_VOICE_MEMOS_REFRESH"}
    if not is_default_voice_memos_source(source_dir):
        return {"command": "refresh-source", "status": "skipped", "reason": "non-default source"}
    if not VOICE_MEMOS_APP_PATH.exists():
        return {"command": "refresh-source", "status": "warning", "reason": "VoiceMemos.app not found"}
    result = subprocess.run(
        ["open", str(VOICE_MEMOS_APP_PATH)],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        return {"command": "refresh-source", "status": "warning", "reason": result.stderr.strip() or "open failed"}
    if wait_seconds > 0:
        time.sleep(wait_seconds)
    return {"command": "refresh-source", "status": "opened", "wait_seconds": wait_seconds}


def recording_timestamp(path: Path) -> datetime:
    match = VOICE_MEMO_STAMP.match(path.stem)
    if match:
        return datetime.strptime(f"{match.group('date')}{match.group('time')}", "%Y%m%d%H%M%S")
    return datetime.fromtimestamp(path.stat().st_mtime)


def recording_day(path: Path) -> str:
    return recording_timestamp(path).strftime("%Y%m%d")


def destination_for(source: Path, data_dir: Path) -> Path:
    stamp = recording_timestamp(source)
    return data_dir / stamp.strftime("%Y%m%d") / f"{stamp.strftime('%Y%m%d_%H%M')}_watch.m4a"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fsync_file(path: Path) -> None:
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError as exc:
        raise RuntimeError(f"refusing unsafe sync staging file: {path}") from exc
    try:
        item_stat = os.fstat(descriptor)
        if not stat.S_ISREG(item_stat.st_mode):
            raise RuntimeError(f"sync staging path is not a regular file: {path}")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sha256_file_at(directory_fd: int, name: str) -> str:
    descriptor = os.open(name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=directory_fd)
    digest = hashlib.sha256()
    try:
        item_stat = os.fstat(descriptor)
        if not stat.S_ISREG(item_stat.st_mode):
            raise ValueError(f"sync destination is not a regular file: {name}")
        with os.fdopen(descriptor, "rb", closefd=True) as handle:
            descriptor = -1
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    return digest.hexdigest()


def _restore_replaced_destination(day_fd: int, recovery_name: str, destination_name: str) -> bool:
    try:
        os.link(
            recovery_name,
            destination_name,
            src_dir_fd=day_fd,
            dst_dir_fd=day_fd,
            follow_symlinks=False,
        )
    except FileExistsError:
        return False
    os.unlink(recovery_name, dir_fd=day_fd)
    return True


def _publish_staged_file(
    staging_fd: int,
    temporary_name: str,
    temporary_path: Path,
    destination: Path,
    expected_destination_hash: str | None,
    expected_staging_identity: tuple[int, int],
) -> None:
    recovery_name: str | None = None
    with open_safe_day_directory(
        destination.parent.parent,
        destination.parent.name,
        create=True,
    ) as (_, day_fd):
        try:
            staged_stat = os.stat(temporary_name, dir_fd=staging_fd, follow_symlinks=False)
            if (
                not stat.S_ISREG(staged_stat.st_mode)
                or (staged_stat.st_dev, staged_stat.st_ino) != expected_staging_identity
            ):
                raise RuntimeError(f"sync staging file changed before publication: {temporary_path}")
            if expected_destination_hash:
                recovery_name = f".{destination.name}.tmp.replaced.{os.getpid()}.{time.time_ns()}"
                try:
                    os.rename(
                        destination.name,
                        recovery_name,
                        src_dir_fd=day_fd,
                        dst_dir_fd=day_fd,
                    )
                except FileNotFoundError as exc:
                    raise RuntimeError(f"sync destination changed before replacement: {destination}") from exc
                if _sha256_file_at(day_fd, recovery_name) != expected_destination_hash:
                    if _restore_replaced_destination(day_fd, recovery_name, destination.name):
                        recovery_name = None
                    raise RuntimeError(f"sync destination changed before replacement: {destination}")
            try:
                os.link(
                    temporary_name,
                    destination.name,
                    src_dir_fd=staging_fd,
                    dst_dir_fd=day_fd,
                    follow_symlinks=False,
                )
            except FileExistsError as exc:
                if recovery_name is not None and _restore_replaced_destination(
                    day_fd,
                    recovery_name,
                    destination.name,
                ):
                    recovery_name = None
                raise RuntimeError(f"sync destination appeared before publication: {destination}") from exc
            published_stat = os.stat(destination.name, dir_fd=day_fd, follow_symlinks=False)
            if (
                not stat.S_ISREG(published_stat.st_mode)
                or (published_stat.st_dev, published_stat.st_ino) != expected_staging_identity
            ):
                raise RuntimeError(f"sync destination changed during publication: {destination}")
            if recovery_name is not None:
                os.unlink(recovery_name, dir_fd=day_fd)
                recovery_name = None
            os.fsync(day_fd)
        except BaseException:
            if recovery_name is not None:
                _restore_replaced_destination(day_fd, recovery_name, destination.name)
            raise


def is_atomic_temporary_name(name: str) -> bool:
    """Recognize private atomic-write files that are never user artifacts."""
    return name.startswith(".") and ".tmp." in name


def safe_day_directory(root: Path, day: str, create: bool = False) -> Path:
    """Return a direct, non-symlink YYYYMMDD child confined to ``root``."""
    validate_day(day)
    root = root.expanduser()
    if root.is_symlink() and not root.exists():
        raise ValueError(f"data root is a broken symlink: {root}")
    if root.exists() and not root.is_dir():
        raise ValueError(f"data root is not a directory: {root}")
    if create:
        root.mkdir(parents=True, exist_ok=True)
    resolved_root = root.resolve()
    directory = root / day
    if directory.is_symlink():
        raise ValueError(f"refusing symlink day directory: {directory}")
    if directory.exists() and not directory.is_dir():
        raise ValueError(f"day path is not a directory: {directory}")
    resolved_directory = directory.resolve(strict=False)
    try:
        relative = resolved_directory.relative_to(resolved_root)
    except ValueError as exc:
        raise ValueError(f"day directory escapes its configured root: {directory}") from exc
    if relative.parts != (day,):
        raise ValueError(f"day directory is not a direct child of its configured root: {directory}")
    if create:
        directory.mkdir(parents=False, exist_ok=True)
        if directory.is_symlink() or directory.resolve() != resolved_directory:
            raise ValueError(f"day directory changed while it was being prepared: {directory}")
    return directory


@contextmanager
def open_safe_day_directory(root: Path, day: str, create: bool = False) -> Iterator[tuple[Path, int]]:
    """Open a validated day directory without following a final symlink."""
    directory = safe_day_directory(root, day, create=create)
    expected = os.stat(directory, follow_symlinks=False)
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(directory, flags)
    try:
        actual = os.fstat(descriptor)
        if (
            not stat.S_ISDIR(actual.st_mode)
            or actual.st_dev != expected.st_dev
            or actual.st_ino != expected.st_ino
        ):
            raise ValueError(f"day directory changed while it was being opened: {directory}")
        yield directory, descriptor
    finally:
        os.close(descriptor)


def _validate_destination_name(day: str, name: str) -> None:
    match = SYNC_DESTINATION_NAME.fullmatch(name)
    if match is None or match.group("day") != day:
        raise ValueError(f"unsafe sync destination name for {day}: {name}")


def _validate_item_destination(item: SyncItem) -> tuple[Path, Path]:
    source = Path(item.source)
    destination = Path(item.destination)
    day = recording_day(source)
    data_dir = destination.parent.parent
    day_dir = safe_day_directory(data_dir, day, create=False)
    if destination.parent != day_dir:
        raise ValueError(f"sync destination is outside its source day directory: {destination}")
    _validate_destination_name(day, destination.name)
    candidates = destination_candidates(source, data_dir, source_id=item.source_id or None)
    if destination not in candidates:
        raise ValueError(f"sync destination was not derived from its source identity: {destination}")
    if destination.is_symlink():
        raise ValueError(f"refusing symlink sync destination: {destination}")
    return source, destination


def source_identity(source: Path, source_dir: Path) -> str:
    """Return a stable identity without depending on discovery order."""
    try:
        relative = source.relative_to(source_dir).as_posix()
    except ValueError:
        relative = str(source.resolve())
    path_hash = hashlib.sha256(relative.encode("utf-8")).hexdigest()
    match = VOICE_MEMO_STAMP.match(source.stem)
    if match:
        return f"voice-memo:{match.group('recording_id').lower()}"
    return f"path:{path_hash}"


def _source_token(source_id: str, length: int = 12) -> str:
    return hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:length]


def destination_candidates(source: Path, data_dir: Path, source_id: str | None = None) -> list[Path]:
    """Return the legacy name followed by source-stable collision names.

    The second-precision legacy name is retained only so existing installations
    can be adopted when its bytes match the source. New collision files use a
    source-derived token and therefore never change when another memo arrives.
    """
    stamp = recording_timestamp(source)
    day_dir = data_dir / stamp.strftime("%Y%m%d")
    second_stamp = stamp.strftime("%Y%m%d_%H%M%S")
    identity = source_id or f"path:{hashlib.sha256(str(source).encode('utf-8')).hexdigest()}"
    candidates: list[Path] = [
        day_dir / f"{stamp.strftime('%Y%m%d_%H%M')}_watch.m4a",
        day_dir / f"{second_stamp}_watch.m4a",
    ]
    candidates.extend(
        day_dir / f"{second_stamp}_{_source_token(identity, length)}_watch.m4a"
        for length in (12, 20, 32, 64)
    )
    return candidates


def sync_manifest_path(data_dir: Path, day: str) -> Path:
    return data_dir / day / SYNC_MANIFEST


def read_sync_manifest(data_dir: Path, day: str) -> dict[str, object]:
    safe_day_directory(data_dir, day, create=False)
    path = sync_manifest_path(data_dir, day)
    if not path.exists():
        return {"version": SYNC_MANIFEST_VERSION, "day": day, "sources": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"sync manifest is unreadable: {path}: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("sources"), dict):
        raise ValueError(f"sync manifest is not a valid object: {path}")
    if payload.get("day") not in {None, day}:
        raise ValueError(f"sync manifest day does not match directory {day}: {path}")
    payload["version"] = SYNC_MANIFEST_VERSION
    payload["day"] = day
    return payload


def _write_sync_manifest(data_dir: Path, day: str, payload: dict[str, object]) -> None:
    encoded = (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    temporary_name = f".{SYNC_MANIFEST}.tmp.{os.getpid()}.{time.time_ns()}"
    with open_safe_day_directory(data_dir, day, create=True) as (_, day_fd):
        temporary_fd: int | None = None
        try:
            temporary_fd = os.open(
                temporary_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
                dir_fd=day_fd,
            )
            with os.fdopen(temporary_fd, "wb", closefd=True) as handle:
                temporary_fd = None
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(
                temporary_name,
                SYNC_MANIFEST,
                src_dir_fd=day_fd,
                dst_dir_fd=day_fd,
            )
            os.fsync(day_fd)
        finally:
            if temporary_fd is not None:
                os.close(temporary_fd)
            try:
                os.unlink(temporary_name, dir_fd=day_fd)
            except FileNotFoundError:
                pass


def _manifest_sources(payload: dict[str, object]) -> dict[str, object]:
    raw = payload.get("sources")
    if not isinstance(raw, dict):
        raise ValueError("sync manifest sources must be an object")
    return raw


def _manifest_destination(day_dir: Path, entry: object) -> Path | None:
    if not isinstance(entry, dict):
        return None
    raw = entry.get("destination")
    if not isinstance(raw, str) or not raw:
        return None
    relative = Path(raw)
    if relative.is_absolute() or len(relative.parts) != 1 or relative.name in {"", ".", ".."}:
        raise ValueError(f"unsafe destination in sync manifest: {raw}")
    _validate_destination_name(day_dir.name, relative.name)
    destination = day_dir / relative
    if destination.is_symlink():
        raise ValueError(f"refusing symlink destination in sync manifest: {raw}")
    return destination


def _entry_is_complete(entry: object) -> bool:
    return isinstance(entry, dict) and str(entry.get("status", "")).lower() in {
        "complete",
        "synced",
        "copied",
        "converted",
        "verified",
        "skip",
        "skipped",
    }


def discover_voice_memos(source_dir: Path) -> list[Path]:
    if not source_dir.exists():
        return []
    ensure_source_readable(source_dir)
    files = [path for path in source_dir.rglob("*") if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS]
    return sorted(files, key=lambda item: (recording_timestamp(item), str(item)))


def destination_complete(
    source: Path,
    destination: Path,
    manifest_entry: object = None,
    source_hash: str | None = None,
) -> bool:
    if not destination.exists():
        return False
    expected_source_hash = source_hash or sha256_file(source)
    if source.suffix.lower() == ".qta":
        if not _entry_is_complete(manifest_entry) or not isinstance(manifest_entry, dict):
            return False
        if manifest_entry.get("source_sha256") != expected_source_hash:
            return False
        expected_destination_hash = manifest_entry.get("destination_sha256")
        if not isinstance(expected_destination_hash, str) or not expected_destination_hash:
            return False
        if sha256_file(destination) != expected_destination_hash:
            return False
        return _converted_audio_is_complete(source, destination)
    if destination.stat().st_size != source.stat().st_size:
        return False
    return sha256_file(destination) == expected_source_hash


def _converted_audio_is_complete(source: Path, destination: Path) -> bool:
    source_duration = audio_stream_duration_seconds(source)
    destination_duration = audio_stream_duration_seconds(destination)
    if source_duration is None or destination_duration is None:
        return False
    tolerance = max(0.05, source_duration * 0.05)
    return abs(destination_duration - source_duration) <= tolerance


def _matching_existing_m4a(source: Path, destination: Path, source_hash: str) -> bool:
    return (
        source.suffix.lower() == ".m4a"
        and destination.exists()
        and not destination.is_symlink()
        and destination.stat().st_size == source.stat().st_size
        and sha256_file(destination) == source_hash
    )


def _reserved_destinations(
    payload: dict[str, object],
    day_dir: Path,
) -> dict[Path, str]:
    reserved: dict[Path, str] = {}
    for source_id, raw_entry in _manifest_sources(payload).items():
        destination = _manifest_destination(day_dir, raw_entry)
        if destination is None:
            continue
        previous = reserved.get(destination)
        if previous is not None and previous != source_id:
            raise ValueError(f"sync manifest assigns {destination.name} to more than one source")
        reserved[destination] = str(source_id)
    return reserved


def _choose_destination(
    source: Path,
    source_id: str,
    source_hash: str,
    data_dir: Path,
    reserved: dict[Path, str],
) -> Path:
    candidates = destination_candidates(source, data_dir, source_id=source_id)
    minute, legacy_second, *stable = candidates

    # Adopt legacy files only when their content proves ownership. Never
    # overwrite an unowned existing file merely because its timestamp matches.
    for candidate in (minute, legacy_second):
        owner = reserved.get(candidate)
        if owner == source_id:
            return candidate
        if owner is None and _matching_existing_m4a(source, candidate, source_hash):
            reserved[candidate] = source_id
            return candidate

    if minute not in reserved and not minute.exists():
        reserved[minute] = source_id
        return minute

    for candidate in stable:
        owner = reserved.get(candidate)
        if owner == source_id:
            return candidate
        if owner is not None:
            continue
        if not candidate.exists() or _matching_existing_m4a(source, candidate, source_hash):
            reserved[candidate] = source_id
            return candidate
    raise RuntimeError(f"all stable sync destinations are occupied for {source}")


def build_sync_plan(source_dir: Path, data_dir: Path, day: str | None = None) -> list[SyncItem]:
    if day is not None:
        validate_day(day)
    items: list[SyncItem] = []
    sources = [
        source
        for source in discover_voice_memos(source_dir)
        if day is None or recording_day(source) == day
    ]
    manifests: dict[str, dict[str, object]] = {}
    reservations: dict[str, dict[Path, str]] = {}
    seen_source_ids: set[str] = set()
    for source in sources:
        source_day = recording_day(source)
        day_dir = safe_day_directory(data_dir, source_day, create=False)
        payload = manifests.setdefault(source_day, read_sync_manifest(data_dir, source_day))
        reserved = reservations.setdefault(source_day, _reserved_destinations(payload, day_dir))
        manifest_sources = _manifest_sources(payload)
        source_id = source_identity(source, source_dir)
        if source_id in seen_source_ids:
            raise ValueError(f"more than one source resolved to the same sync identity: {source}")
        seen_source_ids.add(source_id)
        source_hash = sha256_file(source)
        entry = manifest_sources.get(source_id)
        destination = _manifest_destination(day_dir, entry)
        if destination is None:
            destination = _choose_destination(
                source,
                source_id,
                source_hash,
                data_dir,
                reserved,
            )
        else:
            if destination not in destination_candidates(source, data_dir, source_id=source_id):
                raise ValueError(f"sync manifest destination was not derived from its source identity: {destination}")
            owner = reserved.get(destination)
            if owner not in {None, source_id}:
                raise ValueError(f"sync manifest destination is already owned by {owner}: {destination}")
            reserved[destination] = source_id
        rebuild = destination.exists()
        destination_sha256_before = sha256_file(destination) if rebuild else ""
        if destination_complete(source, destination, manifest_entry=entry, source_hash=source_hash):
            action = "skip"
            reason = "destination verified by source ownership"
        elif source.suffix.lower() == ".qta":
            action = "convert"
            reason = "destination is incomplete; rebuilding conversion" if rebuild else "qta source requires m4a conversion"
        else:
            action = "copy"
            if not rebuild:
                reason = "new m4a source"
            elif destination.stat().st_size != source.stat().st_size:
                reason = "destination size differs from source; rebuilding truncated copy"
            else:
                reason = "destination contents differ from source; rebuilding stale copy"
        items.append(
            SyncItem(
                str(source),
                str(destination),
                action,
                reason,
                source_id=source_id,
                source_sha256=source_hash,
                destination_sha256_before=destination_sha256_before,
            )
        )
    return items


def execute_sync_plan(
    plan: list[SyncItem],
    dry_run: bool = False,
    on_complete: Callable[[SyncItem], None] | None = None,
) -> list[SyncItem]:
    if dry_run:
        return plan
    executed: list[SyncItem] = []
    for item in plan:
        source, destination = _validate_item_destination(item)
        if item.action == "copy":
            copy_recording_atomic(
                source,
                destination,
                expected_source_hash=item.source_sha256 or None,
                expected_destination_hash=item.destination_sha256_before or None,
            )
        elif item.action == "convert":
            convert_qta_to_m4a(
                source,
                destination,
                expected_source_hash=item.source_sha256 or None,
                expected_destination_hash=item.destination_sha256_before or None,
            )
        elif item.action != "skip":
            raise ValueError(f"unknown sync action: {item.action}")
        executed.append(item)
        if on_complete is not None:
            on_complete(item)
    return executed


def _open_private_directory_at(parent_fd: int, name: str) -> int:
    try:
        os.mkdir(name, 0o700, dir_fd=parent_fd)
    except FileExistsError:
        pass
    expected = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    if not stat.S_ISDIR(expected.st_mode):
        raise RuntimeError(f"sync staging component is not a directory: {name}")
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(name, flags, dir_fd=parent_fd)
    try:
        actual = os.fstat(descriptor)
        if (
            not stat.S_ISDIR(actual.st_mode)
            or actual.st_dev != expected.st_dev
            or actual.st_ino != expected.st_ino
        ):
            raise RuntimeError(f"sync staging component changed while opening: {name}")
        if actual.st_uid != os.geteuid():
            raise RuntimeError(f"sync staging component is owned by another user: {name}")
        os.fchmod(descriptor, 0o700)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


@contextmanager
def _open_sync_staging_file(
    destination: Path,
) -> Iterator[tuple[Path, int, str, int, tuple[int, int]]]:
    data_dir = destination.parent.parent
    safe_day_directory(data_dir, destination.parent.name, create=True)
    data_root = data_dir.expanduser().resolve()
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    data_fd = os.open(data_root, flags)
    staging_root_fd = -1
    staging_day_fd = -1
    temporary_fd = -1
    temporary_name = f".{destination.name}.tmp.{os.getpid()}.{time.time_ns()}"
    temporary_path = data_root / SYNC_STAGING_DIR / destination.parent.name / temporary_name
    try:
        staging_root_fd = _open_private_directory_at(data_fd, SYNC_STAGING_DIR)
        staging_day_fd = _open_private_directory_at(staging_root_fd, destination.parent.name)
        temporary_fd = os.open(
            temporary_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=staging_day_fd,
        )
        temporary_stat = os.fstat(temporary_fd)
        if not stat.S_ISREG(temporary_stat.st_mode):
            raise RuntimeError(f"sync staging file is not regular: {temporary_path}")
        yield (
            temporary_path,
            staging_day_fd,
            temporary_name,
            temporary_fd,
            (temporary_stat.st_dev, temporary_stat.st_ino),
        )
    finally:
        try:
            if temporary_fd >= 0:
                os.close(temporary_fd)
        finally:
            try:
                if staging_day_fd >= 0:
                    try:
                        try:
                            os.unlink(temporary_name, dir_fd=staging_day_fd)
                        except FileNotFoundError:
                            pass
                    finally:
                        os.close(staging_day_fd)
            finally:
                try:
                    if staging_root_fd >= 0:
                        os.close(staging_root_fd)
                finally:
                    os.close(data_fd)


def _remove_stale_sync_staging(data_dir: Path) -> None:
    staging_root = data_dir / SYNC_STAGING_DIR
    if not staging_root.exists() and not staging_root.is_symlink():
        return
    if staging_root.is_symlink() or not staging_root.is_dir():
        raise RuntimeError(f"sync staging path is not a private directory: {staging_root}")
    shutil.rmtree(staging_root)


def _expected_source_hash(source: Path, expected_source_hash: str | None) -> str:
    actual = sha256_file(source)
    if expected_source_hash and actual != expected_source_hash:
        raise RuntimeError(f"source changed before it could be synced: {source}")
    return expected_source_hash or actual


def _copy_source_to_descriptor(source: Path, destination_fd: int) -> tuple[int, str]:
    source_fd = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    digest = hashlib.sha256()
    total = 0
    try:
        source_stat = os.fstat(source_fd)
        if not stat.S_ISREG(source_stat.st_mode):
            raise RuntimeError(f"sync source is not a regular file: {source}")
        while True:
            chunk = os.read(source_fd, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
            view = memoryview(chunk)
            while view:
                written = os.write(destination_fd, view)
                view = view[written:]
    finally:
        os.close(source_fd)
    return total, digest.hexdigest()


def _assert_staging_identity(
    staging_fd: int,
    name: str,
    expected_identity: tuple[int, int],
    path: Path,
) -> None:
    current = os.stat(name, dir_fd=staging_fd, follow_symlinks=False)
    if (
        not stat.S_ISREG(current.st_mode)
        or (current.st_dev, current.st_ino) != expected_identity
    ):
        raise RuntimeError(f"sync staging file changed while it was being prepared: {path}")


def copy_recording_atomic(
    source: Path,
    destination: Path,
    expected_source_hash: str | None = None,
    expected_destination_hash: str | None = None,
) -> None:
    planned_hash = _expected_source_hash(source, expected_source_hash)
    with _open_sync_staging_file(destination) as (
        temporary,
        staging_fd,
        temporary_name,
        temporary_fd,
        temporary_identity,
    ):
        copied_size, copied_hash = _copy_source_to_descriptor(source, temporary_fd)
        current_source_hash = sha256_file(source)
        if current_source_hash != planned_hash:
            raise RuntimeError(f"source changed while it was being copied: {source}")
        if copied_hash != planned_hash:
            source_size = source.stat().st_size
            if copied_size != source_size:
                raise RuntimeError(
                    f"sync copy wrote {copied_size} bytes but the source has {source_size} bytes: {destination}"
                )
            raise RuntimeError(f"sync copy checksum differs from source: {destination}")
        os.fsync(temporary_fd)
        _fsync_file(temporary)
        _assert_staging_identity(staging_fd, temporary_name, temporary_identity, temporary)
        _expected_source_hash(source, planned_hash)
        _publish_staged_file(
            staging_fd,
            temporary_name,
            temporary,
            destination,
            expected_destination_hash,
            temporary_identity,
        )
        os.fsync(staging_fd)


def convert_qta_to_m4a(
    source: Path,
    destination: Path,
    expected_source_hash: str | None = None,
    expected_destination_hash: str | None = None,
) -> None:
    planned_hash = _expected_source_hash(source, expected_source_hash)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("syncing .qta files requires ffmpeg so the output is a real .m4a file")
    with _open_sync_staging_file(destination) as (
        temporary,
        staging_fd,
        temporary_name,
        temporary_fd,
        temporary_identity,
    ):
        subprocess.run(
            [
                ffmpeg,
                "-xerror",
                "-i",
                str(source),
                "-map",
                "0:a:0",
                "-vn",
                "-c:a",
                "aac",
                "-f",
                "ipod",
                "-movflags",
                "+frag_keyframe+empty_moov",
                "pipe:1",
            ],
            check=True,
            stdout=temporary_fd,
            stderr=subprocess.PIPE,
        )
        os.fsync(temporary_fd)
        temporary_stat = os.fstat(temporary_fd)
        _assert_staging_identity(staging_fd, temporary_name, temporary_identity, temporary)
        if temporary_stat.st_size == 0:
            raise RuntimeError(f"ffmpeg produced an empty converted recording: {destination}")
        if sha256_file(source) != planned_hash:
            raise RuntimeError(f"source changed while it was being converted: {source}")
        if not _converted_audio_is_complete(source, temporary):
            raise RuntimeError(f"ffmpeg produced an invalid converted recording: {destination}")
        _fsync_file(temporary)
        _assert_staging_identity(staging_fd, temporary_name, temporary_identity, temporary)
        _expected_source_hash(source, planned_hash)
        _publish_staged_file(
            staging_fd,
            temporary_name,
            temporary,
            destination,
            expected_destination_hash,
            temporary_identity,
        )
        os.fsync(staging_fd)


def _reserve_sync_items(data_dir: Path, plan: list[SyncItem]) -> None:
    """Persist destination ownership before any copy or conversion is published."""
    payloads: dict[str, dict[str, object]] = {}
    changed_days: set[str] = set()
    now_iso = datetime.now().isoformat(timespec="seconds")
    for item in plan:
        if item.action == "skip":
            continue
        source = Path(item.source)
        destination = Path(item.destination)
        day = recording_day(source)
        day_dir = safe_day_directory(data_dir, day, create=True)
        _validate_item_destination(item)
        try:
            relative_destination = destination.relative_to(day_dir)
        except ValueError as exc:
            raise ValueError(f"sync destination is outside its day directory: {destination}") from exc
        if len(relative_destination.parts) != 1:
            raise ValueError(f"sync destination must be directly inside its day directory: {destination}")
        payload = payloads.setdefault(day, read_sync_manifest(data_dir, day))
        sources = _manifest_sources(payload)
        source_stat = source.stat()
        current_source_hash = sha256_file(source)
        if item.source_sha256 and current_source_hash != item.source_sha256:
            raise RuntimeError(f"source changed before destination ownership could be reserved: {source}")
        source_id = item.source_id or source_identity(source, source.parent)
        pending: dict[str, object] = {
            "source_path": str(source),
            "source_name": source.name,
            "source_type": source.suffix.lower().lstrip("."),
            "source_bytes": source_stat.st_size,
            "source_mtime_ns": source_stat.st_mtime_ns,
            "source_sha256": item.source_sha256 or current_source_hash,
            "destination": relative_destination.as_posix(),
            "status": "pending",
            "updated_at": now_iso,
        }
        if sources.get(source_id) != pending:
            sources[source_id] = pending
            payload["version"] = SYNC_MANIFEST_VERSION
            payload["day"] = day
            payload["updated_at"] = now_iso
            changed_days.add(day)
    for day in sorted(changed_days):
        _write_sync_manifest(data_dir, day, payloads[day])


def _record_completed_sync(data_dir: Path, item: SyncItem) -> None:
    source, destination = _validate_item_destination(item)
    day = recording_day(source)
    day_dir = safe_day_directory(data_dir, day, create=True)
    try:
        relative_destination = destination.relative_to(day_dir)
    except ValueError as exc:
        raise ValueError(f"sync destination is outside its day directory: {destination}") from exc
    if len(relative_destination.parts) != 1:
        raise ValueError(f"sync destination must be directly inside its day directory: {destination}")
    if not destination.exists():
        raise RuntimeError(f"sync destination was not published: {destination}")
    source_hash = sha256_file(source)
    if item.source_sha256 and source_hash != item.source_sha256:
        raise RuntimeError(f"source changed while it was being synced: {source}")
    destination_hash = sha256_file(destination)
    if source.suffix.lower() == ".m4a" and destination_hash != source_hash:
        raise RuntimeError(f"published sync destination does not match source: {destination}")

    payload = read_sync_manifest(data_dir, day)
    sources = _manifest_sources(payload)
    source_stat = source.stat()
    destination_stat = destination.stat()
    entry: dict[str, object] = {
        "source_path": str(source),
        "source_name": source.name,
        "source_type": source.suffix.lower().lstrip("."),
        "source_bytes": source_stat.st_size,
        "source_mtime_ns": source_stat.st_mtime_ns,
        "source_sha256": source_hash,
        "destination": relative_destination.as_posix(),
        "destination_bytes": destination_stat.st_size,
        "destination_mtime_ns": destination_stat.st_mtime_ns,
        "destination_sha256": destination_hash,
        "status": "complete",
    }
    if source.suffix.lower() == ".qta":
        source_duration = audio_stream_duration_seconds(source)
        duration = audio_stream_duration_seconds(destination)
        if source_duration is None or duration is None or not _converted_audio_is_complete(source, destination):
            raise RuntimeError(f"converted sync destination failed media validation: {destination}")
        entry["source_duration_seconds"] = source_duration
        entry["destination_duration_seconds"] = duration
    source_id = item.source_id or source_identity(source, source.parent)
    existing = sources.get(source_id)
    if isinstance(existing, dict):
        comparable_existing = {key: value for key, value in existing.items() if key != "updated_at"}
        if comparable_existing == entry:
            return
    now_iso = datetime.now().isoformat(timespec="seconds")
    entry["updated_at"] = now_iso
    sources[source_id] = entry
    payload["version"] = SYNC_MANIFEST_VERSION
    payload["day"] = day
    payload["updated_at"] = now_iso
    _write_sync_manifest(data_dir, day, payload)


@contextmanager
def sync_lock(data_dir: Path) -> Iterator[None]:
    """Serialize mutating syncs while allowing the kernel to release on crash."""
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / SYNC_LOCK
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f"another sync is already active: {path}") from exc
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def sync_voice_memos(
    source_dir: Path,
    data_dir: Path,
    dry_run: bool = False,
    day: str | None = None,
    refresh_source: bool = False,
) -> dict[str, object]:
    if day is not None:
        validate_day(day)
    refresh_summary = refresh_voice_memos_source(source_dir) if refresh_source and not dry_run else None
    if dry_run:
        plan = build_sync_plan(source_dir, data_dir, day=day)
    else:
        with sync_lock(data_dir):
            _remove_stale_sync_staging(data_dir)
            try:
                plan = build_sync_plan(source_dir, data_dir, day=day)
                _reserve_sync_items(data_dir, plan)
                execute_sync_plan(
                    plan,
                    on_complete=lambda item: _record_completed_sync(data_dir, item),
                )
            finally:
                try:
                    _remove_stale_sync_staging(data_dir)
                except Exception as exc:  # best-effort cleanup must not mask an in-flight sync error
                    print(f"warning: failed to remove sync staging: {exc}", file=sys.stderr)
    counts = {"copy": 0, "convert": 0, "skip": 0}
    for item in plan:
        counts[item.action] = counts.get(item.action, 0) + 1
    return {
        "command": "sync",
        "dry_run": dry_run,
        "source_dir": str(source_dir),
        "data_dir": str(data_dir),
        "day": day,
        "counts": counts,
        "items": [asdict(item) for item in plan],
        "source_refresh": refresh_summary,
    }

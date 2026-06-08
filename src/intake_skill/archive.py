from __future__ import annotations

import hashlib
import json
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from .sync import discover_voice_memos, recording_day


DEFAULT_ARCHIVE_DIR = "~/Library/Mobile Documents/com~apple~CloudDocs/IntakeSkillArchive/"
DEFAULT_HOT_DAYS = 30
DEFAULT_CLOUD_DAYS = 365
ARCHIVE_MANIFEST = "archive_manifest.json"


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
    return sorted(path for path in source_day_dir.rglob("*") if path.is_file())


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
    path.write_text(json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def read_archive_manifest(archive_dir: Path, day: str) -> dict[str, object] | None:
    path = archive_manifest_path(archive_dir, day)
    if not path.exists():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"archive manifest is not a JSON object: {path}")
    return dict(payload)


def archive_verified(archive_dir: Path, day: str) -> bool:
    manifest = read_archive_manifest(archive_dir, day)
    if not manifest or manifest.get("status") != "verified":
        return False
    for item in manifest.get("files", []):
        if not isinstance(item, dict):
            return False
        destination = Path(str(item.get("destination_path", "")))
        expected_hash = str(item.get("sha256", ""))
        if not destination.exists() or not expected_hash:
            return False
        if sha256_file(destination) != expected_hash:
            return False
    return True


def archive_day(
    data_dir: Path,
    day: str,
    archive_dir: Path,
    dry_run: bool = False,
    now: datetime | None = None,
    require_archive_parent: bool = False,
) -> dict[str, object]:
    source_day_dir = data_dir / day
    destination_day_dir = archive_day_dir(archive_dir, day)
    manifest_path = archive_manifest_path(archive_dir, day)
    audio_files = _audio_files_for_archive(source_day_dir)
    source_files = _source_files_for_archive(source_day_dir)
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
        }
    if require_archive_parent and not archive_dir.parent.exists():
        raise FileNotFoundError(f"iCloud Drive archive parent is unavailable: {archive_dir.parent}")

    items: list[dict[str, object]] = []
    total_bytes = 0
    for source in source_files:
        relative_path = source.relative_to(source_day_dir).as_posix()
        destination = destination_day_dir / relative_path
        checksum = sha256_file(source)
        total_bytes += source.stat().st_size
        action = "copy"
        if destination.exists():
            destination_hash = sha256_file(destination)
            if destination_hash != checksum:
                raise ValueError(f"archive destination exists with different sha256: {destination}")
            action = "skip"
        items.append({**_manifest_file_entry(source, destination, relative_path, checksum=checksum), "action": action})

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
        "items": items,
    }
    if dry_run:
        return summary

    destination_day_dir.mkdir(parents=True, exist_ok=True)
    for item in items:
        if item["action"] == "skip":
            continue
        source = Path(str(item["source_path"]))
        destination = Path(str(item["destination_path"]))
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        copied_hash = sha256_file(destination)
        if copied_hash != item["sha256"]:
            raise ValueError(f"archive verification failed after copy: {destination}")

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
        "files": [{key: value for key, value in item.items() if key != "action"} for item in items],
    }
    _write_json(manifest_path, manifest)
    summary["verified_at"] = verified_at
    return summary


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


def _local_audio_candidates(data_dir: Path, archive_dir: Path, hot_days: int, now: datetime | None = None) -> tuple[list[Path], list[dict[str, object]]]:
    prune: list[Path] = []
    kept: list[dict[str, object]] = []
    if not data_dir.exists():
        return prune, kept
    verified_days = _verified_manifest_days(archive_dir)
    for directory in sorted(path for path in data_dir.iterdir() if path.is_dir() and _valid_day(path.name)):
        day = directory.name
        audio_files = sorted(directory.glob("*.m4a"))
        if not audio_files or not _older_than(day, hot_days, now=now):
            continue
        if day not in verified_days or not archive_verified(archive_dir, day):
            kept.extend({"path": str(path), "day": day, "reason": "archive not verified"} for path in audio_files)
            continue
        prune.extend(audio_files)
    return prune, kept


def _cloud_archive_candidates(archive_dir: Path, cloud_days: int, now: datetime | None = None) -> list[Path]:
    if not archive_dir.exists():
        return []
    candidates: list[Path] = []
    for directory in sorted(path for path in archive_dir.iterdir() if path.is_dir() and _valid_day(path.name)):
        manifest = directory / ARCHIVE_MANIFEST
        if not manifest.exists() or not _older_than(directory.name, cloud_days, now=now):
            continue
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict) and str(payload.get("day")) == directory.name:
            candidates.append(directory)
    return candidates


def voice_memos_cleanup_candidates(source_dir: Path, archive_dir: Path, hot_days: int, now: datetime | None = None) -> list[dict[str, object]]:
    if not source_dir.exists():
        return []
    verified_days = _verified_manifest_days(archive_dir)
    candidates: list[dict[str, object]] = []
    for source in discover_voice_memos(source_dir):
        day = recording_day(source)
        if day not in verified_days or not _older_than(day, hot_days, now=now):
            continue
        candidates.append(
            {
                "source": str(source),
                "day": day,
                "bytes": source.stat().st_size,
                "reason": "archived and older than local hot retention; delete manually in Voice Memos after review",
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
            "cloud_archives_pruned": [],
            "voice_memos_cleanup_candidates": [],
        }

    local_prune, local_kept = _local_audio_candidates(data_dir, archive_dir, hot_days, now=now)
    cloud_prune = _cloud_archive_candidates(archive_dir, cloud_days, now=now)
    source_candidates = voice_memos_cleanup_candidates(source_dir, archive_dir, hot_days, now=now)
    outputs: dict[str, str] = {}
    if not dry_run and write_cleanup_list:
        outputs = write_voice_memos_cleanup_candidates(logs_dir, source_candidates, now=now)
    if not dry_run:
        for path in local_prune:
            path.unlink()
        for directory in cloud_prune:
            shutil.rmtree(directory)
    return {
        "command": "retention",
        "status": "applied" if not dry_run else "planned",
        "dry_run": dry_run,
        "archive_dir": str(archive_dir),
        "hot_days": hot_days,
        "cloud_days": cloud_days,
        "local_audio_pruned": [str(path) for path in local_prune],
        "local_audio_kept": local_kept,
        "cloud_archives_pruned": [str(path) for path in cloud_prune],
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
            total_bytes += int(manifest.get("total_bytes", 0) or 0)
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

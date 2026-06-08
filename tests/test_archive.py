from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import pytest

from intake_skill import archive


def write_file(path: Path, content: bytes | str, stamp: datetime | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    if stamp is not None:
        timestamp = stamp.timestamp()
        os.utime(path, (timestamp, timestamp))


def test_archive_day_dry_run_plans_without_writing(tmp_path: Path) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    day_dir = data / "20260512"
    write_file(day_dir / "20260512_0930_watch.m4a", b"audio")
    write_file(day_dir / "transcript_20260512.csv", "speaker,content\n,hello\n")

    summary = archive.archive_day(data, "20260512", archive_dir, dry_run=True)

    assert summary["status"] == "planned"
    assert summary["audio_count"] == 1
    assert summary["file_count"] == 2
    assert not archive_dir.exists()


def test_archive_day_copies_manifest_and_is_idempotent(tmp_path: Path) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    day_dir = data / "20260512"
    write_file(day_dir / "20260512_0930_watch.m4a", b"audio")
    write_file(day_dir / "daily_20260512.md", "# Daily\n")

    first = archive.archive_day(data, "20260512", archive_dir, dry_run=False)
    second = archive.archive_day(data, "20260512", archive_dir, dry_run=False)

    manifest_path = archive_dir / "20260512" / "archive_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert first["status"] == "verified"
    assert second["status"] == "verified"
    assert {item["action"] for item in second["items"]} == {"skip"}
    assert manifest["status"] == "verified"
    assert manifest["day"] == "20260512"
    assert archive.archive_verified(archive_dir, "20260512") is True


def test_archive_day_reports_hash_mismatch(tmp_path: Path) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    day_dir = data / "20260512"
    write_file(day_dir / "20260512_0930_watch.m4a", b"audio")

    archive.archive_day(data, "20260512", archive_dir, dry_run=False)
    write_file(archive_dir / "20260512" / "20260512_0930_watch.m4a", b"changed")

    with pytest.raises(ValueError, match="different sha256"):
        archive.archive_day(data, "20260512", archive_dir, dry_run=False)


def test_retention_prunes_only_verified_old_local_audio(tmp_path: Path) -> None:
    data = tmp_path / "data"
    source = tmp_path / "source"
    archive_dir = tmp_path / "archive"
    logs = tmp_path / "logs"
    old_day = "20260501"
    newer_day = "20260601"
    old_dir = data / old_day
    newer_dir = data / newer_day
    source_stamp = datetime(2026, 5, 1, 9, 30)
    old_audio = old_dir / "20260501_0930_watch.m4a"
    old_transcript = old_dir / "transcript_20260501.csv"
    newer_audio = newer_dir / "20260601_0930_watch.m4a"
    source_audio = source / "old-source.m4a"
    write_file(old_audio, b"old audio")
    write_file(old_transcript, "speaker,content\n,old\n")
    write_file(newer_audio, b"newer audio")
    write_file(source_audio, b"source audio", stamp=source_stamp)
    archive.archive_day(data, old_day, archive_dir, dry_run=False)

    dry_run = archive.run_retention(
        data,
        source,
        archive_dir,
        logs,
        dry_run=True,
        hot_days=30,
        cloud_days=365,
        now=datetime(2026, 6, 7),
    )
    assert str(old_audio) in dry_run["local_audio_pruned"]
    assert old_audio.exists()

    applied = archive.run_retention(
        data,
        source,
        archive_dir,
        logs,
        dry_run=False,
        hot_days=30,
        cloud_days=365,
        now=datetime(2026, 6, 7),
    )

    assert not old_audio.exists()
    assert old_transcript.exists()
    assert newer_audio.exists()
    assert source_audio.exists()
    assert applied["voice_memos_cleanup_candidates"][0]["source"] == str(source_audio)
    assert Path(applied["candidate_outputs"]["json_path"]).exists()
    assert Path(applied["candidate_outputs"]["markdown_path"]).exists()


def test_retention_does_not_prune_unverified_audio_and_removes_expired_cloud_archive(tmp_path: Path) -> None:
    data = tmp_path / "data"
    source = tmp_path / "source"
    archive_dir = tmp_path / "archive"
    logs = tmp_path / "logs"
    unverified_audio = data / "20260501" / "20260501_0930_watch.m4a"
    write_file(unverified_audio, b"keep me")
    expired_day_dir = archive_dir / "20250501"
    write_file(expired_day_dir / "old.m4a", b"old cloud")
    write_file(
        expired_day_dir / "archive_manifest.json",
        json.dumps({"status": "verified", "day": "20250501", "total_bytes": 9, "files": []}),
    )

    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        logs,
        dry_run=False,
        hot_days=30,
        cloud_days=365,
        now=datetime(2026, 6, 7),
    )

    assert unverified_audio.exists()
    assert summary["local_audio_kept"][0]["reason"] == "archive not verified"
    assert str(expired_day_dir) in summary["cloud_archives_pruned"]
    assert not expired_day_dir.exists()

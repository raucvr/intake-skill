from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import pytest

from intake_skill import archive
from intake_skill import sync


def write_file(path: Path, content: bytes | str, stamp: datetime | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    if stamp is not None:
        timestamp = stamp.timestamp()
        os.utime(path, (timestamp, timestamp))


def write_sync_manifest(day_dir: Path, source: Path, destination: Path, status: str = "complete") -> Path:
    path = day_dir / "sync_manifest.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "sources": {
                    source.name: {
                        "source_path": str(source),
                        "source_sha256": archive.sha256_file(source),
                        "destination": destination.name,
                        "destination_sha256": archive.sha256_file(destination),
                        "status": status,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return path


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


def test_archive_excludes_only_asr_segments_and_removes_historical_residue(tmp_path: Path) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    day = "20260512"
    day_dir = data / day
    archived_day = archive_dir / day
    write_file(day_dir / f"{day}_0930_watch.m4a", b"audio")
    write_file(day_dir / ".asr_segments" / "clip" / "part.m4a", b"working audio")
    write_file(day_dir / ".sync_metadata.json", "{}")
    write_file(archived_day / ".asr_segments" / "old" / "part.m4a", b"old working audio")

    summary = archive.archive_day(data, day, archive_dir, dry_run=False)

    manifest = json.loads((archived_day / "archive_manifest.json").read_text(encoding="utf-8"))
    relative_paths = {item["relative_path"] for item in manifest["files"]}
    assert ".sync_metadata.json" in relative_paths
    assert not any(".asr_segments" in path for path in relative_paths)
    assert not (archived_day / ".asr_segments").exists()
    assert str(archived_day / ".asr_segments") in summary["working_dirs_removed"]
    assert archive.archive_verified(archive_dir, day) is True


def test_archive_excludes_stale_atomic_sync_temporary(tmp_path: Path) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    day = "20260512"
    day_dir = data / day
    stale = day_dir / f".{day}_0930_watch.m4a.tmp.123.456"
    write_file(day_dir / f"{day}_0930_watch.m4a", b"complete audio")
    write_file(stale, b"partial private audio")

    summary = archive.archive_day(data, day, archive_dir, dry_run=False)

    manifest = json.loads((archive_dir / day / "archive_manifest.json").read_text(encoding="utf-8"))
    assert stale.exists()
    assert str(stale) in summary["working_files_excluded"]
    assert all(".tmp." not in item["relative_path"] for item in manifest["files"])
    assert not list((archive_dir / day).glob(".*.tmp.*"))
    assert archive.archive_verified(archive_dir, day) is True


def test_mutating_archive_refuses_an_active_sync_lock(tmp_path: Path) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    day = "20260512"
    write_file(data / day / f"{day}_0930_watch.m4a", b"audio")

    with sync.sync_lock(data):
        with pytest.raises(RuntimeError, match="another sync is already active"):
            archive.archive_day(data, day, archive_dir, dry_run=False)

    assert not archive_dir.exists()


def test_archive_refuses_a_symlink_source_day(tmp_path: Path) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    external = tmp_path / "external-day"
    day = "20260512"
    data.mkdir()
    write_file(external / f"{day}_0930_watch.m4a", b"external audio")
    (data / day).symlink_to(external, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink day directory"):
        archive.archive_day(data, day, archive_dir, dry_run=False)

    assert not archive_dir.exists()
    assert (external / f"{day}_0930_watch.m4a").exists()


def test_archive_publish_stays_bound_to_open_day_if_path_is_swapped(
    tmp_path: Path,
    monkeypatch,
) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    external = tmp_path / "external-archive-day"
    backup = tmp_path / "original-archive-day"
    day = "20260512"
    audio_name = f"{day}_0930_watch.m4a"
    write_file(data / day / audio_name, b"archived-audio")
    external.mkdir()
    (external / audio_name).write_bytes(b"external-must-survive")
    original_copy = archive._copy_file_atomic
    swapped = False

    def swapping_copy(
        source,
        destination_day_fd,
        relative_value,
        expected_hash,
        expected_destination_hash=None,
    ):  # noqa: ANN001
        nonlocal swapped
        if not swapped:
            (archive_dir / day).rename(backup)
            (archive_dir / day).symlink_to(external, target_is_directory=True)
            swapped = True
        return original_copy(
            source,
            destination_day_fd,
            relative_value,
            expected_hash,
            expected_destination_hash,
        )

    monkeypatch.setattr(archive, "_copy_file_atomic", swapping_copy)

    with pytest.raises(ValueError, match="archive verification failed"):
        archive.archive_day(data, day, archive_dir, dry_run=False)

    assert swapped is True
    assert (external / audio_name).read_bytes() == b"external-must-survive"
    assert (backup / audio_name).read_bytes() == b"archived-audio"
    assert (backup / "archive_manifest.json").exists()


def test_archive_never_overwrites_a_file_created_during_publish(
    tmp_path: Path,
    monkeypatch,
) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    day = "20260512"
    audio_name = f"{day}_0930_watch.m4a"
    write_file(data / day / audio_name, b"archived-audio")
    original_publish = archive._publish_temporary_at
    created = False

    def create_concurrent_file(
        directory_fd,
        temporary_name,
        name,
        expected_destination_hash,
    ):  # noqa: ANN001
        nonlocal created
        if not created and name == audio_name:
            descriptor = os.open(
                name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600,
                dir_fd=directory_fd,
            )
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(b"irreplaceable-concurrent-file")
            created = True
        return original_publish(
            directory_fd,
            temporary_name,
            name,
            expected_destination_hash,
        )

    monkeypatch.setattr(archive, "_publish_temporary_at", create_concurrent_file)

    with pytest.raises(RuntimeError, match="appeared before publication"):
        archive.archive_day(data, day, archive_dir, dry_run=False)

    assert created is True
    assert (archive_dir / day / audio_name).read_bytes() == b"irreplaceable-concurrent-file"


def test_archive_verified_rejects_residual_asr_segments(tmp_path: Path) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    day = "20260512"
    write_file(data / day / f"{day}_0930_watch.m4a", b"audio")
    archive.archive_day(data, day, archive_dir, dry_run=False)
    write_file(archive_dir / day / ".asr_segments" / "clip" / "part.m4a", b"working audio")

    assert archive.archive_verified(archive_dir, day) is False


def test_archive_day_rechecks_full_manifest_after_writing(tmp_path: Path, monkeypatch) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    day = "20260512"
    write_file(data / day / f"{day}_0930_watch.m4a", b"audio")
    monkeypatch.setattr(archive, "archive_verified", lambda archive_root, archive_day: False)

    with pytest.raises(ValueError, match="after writing manifest"):
        archive.archive_day(data, day, archive_dir, dry_run=False)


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
    old_segments = old_dir / ".asr_segments"
    old_transcript = old_dir / "transcript_20260501.csv"
    newer_audio = newer_dir / "20260601_0930_watch.m4a"
    source_audio = source / "old-source.m4a"
    write_file(old_audio, b"old audio")
    write_file(old_segments / "clip" / "part.m4a", b"working audio")
    write_file(old_transcript, "speaker,content\n,old\n")
    write_file(newer_audio, b"newer audio")
    write_file(source_audio, b"old audio", stamp=source_stamp)
    write_sync_manifest(old_dir, source_audio, old_audio)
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
    assert str(old_segments) in dry_run["working_dirs_pruned"]
    assert str(old_segments) not in dry_run["local_audio_pruned"]
    assert old_audio.exists()
    assert old_segments.exists()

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
    assert not old_segments.exists()
    assert applied["working_dirs_pruned"] == [str(old_segments)]
    assert applied["local_audio_pruned"] == [str(old_audio)]
    assert old_transcript.exists()
    assert newer_audio.exists()
    assert source_audio.exists()
    assert applied["voice_memos_cleanup_candidates"][0]["source"] == str(source_audio)
    assert applied["voice_memos_cleanup_candidates"][0]["proof"] == "sync-manifest"
    assert Path(applied["candidate_outputs"]["json_path"]).exists()
    assert Path(applied["candidate_outputs"]["markdown_path"]).exists()


def test_retention_does_not_prune_unverified_audio_and_removes_expired_cloud_archive(tmp_path: Path) -> None:
    data = tmp_path / "data"
    source = tmp_path / "source"
    archive_dir = tmp_path / "archive"
    logs = tmp_path / "logs"
    unverified_audio = data / "20260501" / "20260501_0930_watch.m4a"
    write_file(unverified_audio, b"keep me")
    expired_audio = data / "20250501" / "20250501_0930_watch.m4a"
    write_file(expired_audio, b"old cloud")
    archive.archive_day(data, "20250501", archive_dir, dry_run=False)
    expired_day_dir = archive_dir / "20250501"
    planned_day_dir = archive_dir / "20240501"
    write_file(planned_day_dir / "partial.m4a", b"partial cloud")
    write_file(
        planned_day_dir / "archive_manifest.json",
        json.dumps({"status": "planned", "day": "20240501", "total_bytes": 13, "files": []}),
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
    assert str(planned_day_dir) not in summary["cloud_archives_pruned"]
    assert planned_day_dir.exists()


def test_retention_removes_orphan_segments_after_audio_was_already_removed(tmp_path: Path) -> None:
    data = tmp_path / "data"
    source = tmp_path / "source"
    archive_dir = tmp_path / "archive"
    logs = tmp_path / "logs"
    source.mkdir()
    day = "20250401"
    day_dir = data / day
    audio = day_dir / f"{day}_0930_watch.m4a"
    segments = day_dir / ".asr_segments"
    write_file(audio, b"audio")
    write_file(segments / "clip" / "part.m4a", b"working audio")
    write_file(day_dir / f"transcript_{day}.csv", "speaker,content\n,old\n")
    archive.archive_day(data, day, archive_dir, dry_run=False)
    audio.unlink()

    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        logs,
        dry_run=False,
        now=datetime(2026, 6, 7),
    )

    assert summary["local_audio_pruned"] == []
    assert summary["working_dirs_pruned"] == [str(segments)]
    assert not segments.exists()
    assert (day_dir / f"transcript_{day}.csv").exists()


def test_retention_keeps_segments_without_verified_archive(tmp_path: Path) -> None:
    data = tmp_path / "data"
    source = tmp_path / "source"
    archive_dir = tmp_path / "archive"
    logs = tmp_path / "logs"
    source.mkdir()
    archive_dir.mkdir()
    day = "20250401"
    segments = data / day / ".asr_segments"
    write_file(segments / "clip" / "part.m4a", b"working audio")

    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        logs,
        dry_run=False,
        now=datetime(2026, 6, 7),
    )

    assert summary["working_dirs_pruned"] == []
    assert summary["working_dirs_kept"][0]["path"] == str(segments)
    assert segments.exists()


def test_retention_never_follows_a_symlink_day_to_external_audio(tmp_path: Path) -> None:
    data = tmp_path / "data"
    source = tmp_path / "source"
    archive_dir = tmp_path / "archive"
    logs = tmp_path / "logs"
    source.mkdir()
    day = "20250401"
    original_day_dir = data / day
    audio = original_day_dir / f"{day}_0930_watch.m4a"
    write_file(audio, b"external audio must survive")
    archive.archive_day(data, day, archive_dir, dry_run=False)
    external_day = tmp_path / "external-day"
    original_day_dir.rename(external_day)
    original_day_dir.symlink_to(external_day, target_is_directory=True)
    external_audio = external_day / audio.name

    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        logs,
        dry_run=False,
        now=datetime(2026, 6, 7),
    )

    assert external_audio.read_bytes() == b"external audio must survive"
    assert original_day_dir.is_symlink()
    assert summary["local_audio_pruned"] == []
    assert summary["working_dirs_pruned"] == []


def test_retention_unlink_stays_bound_to_open_day_if_path_is_swapped(
    tmp_path: Path,
    monkeypatch,
) -> None:
    data = tmp_path / "data"
    source = tmp_path / "source"
    archive_dir = tmp_path / "archive"
    external = tmp_path / "external-day"
    backup = tmp_path / "original-day"
    logs = tmp_path / "logs"
    source.mkdir()
    external.mkdir()
    day = "20250401"
    audio_name = f"{day}_0930_watch.m4a"
    audio = data / day / audio_name
    write_file(audio, b"archived-audio")
    archive.archive_day(data, day, archive_dir, dry_run=False)
    (external / audio_name).write_bytes(b"external-must-survive")
    original_hash_at = archive._sha256_file_at
    swapped = False

    def swapping_hash(directory_fd, name):  # noqa: ANN001
        nonlocal swapped
        result = original_hash_at(directory_fd, name)
        if not swapped:
            (data / day).rename(backup)
            (data / day).symlink_to(external, target_is_directory=True)
            swapped = True
        return result

    monkeypatch.setattr(archive, "_sha256_file_at", swapping_hash)

    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        logs,
        dry_run=False,
        cloud_days=10_000,
        now=datetime(2026, 6, 7),
    )

    assert swapped is True
    assert (external / audio_name).read_bytes() == b"external-must-survive"
    assert not (backup / audio_name).exists()
    assert summary["local_audio_pruned"] == [str(audio)]


def test_cleanup_candidates_require_per_recording_archive_proof(tmp_path: Path) -> None:
    data = tmp_path / "data"
    source = tmp_path / "source"
    archive_dir = tmp_path / "archive"
    logs = tmp_path / "logs"
    source.mkdir()
    day = "20250401"
    destination = data / day / f"{day}_0930_watch.m4a"
    source_audio = source / f"{day} 093000-AA11.m4a"
    write_file(destination, b"archived audio")
    write_file(source_audio, b"different source bytes")
    archive.archive_day(data, day, archive_dir, dry_run=False)

    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        logs,
        dry_run=True,
        now=datetime(2026, 6, 7),
    )

    assert summary["voice_memos_cleanup_candidates"] == []


def test_tampered_archive_produces_no_cleanup_candidates(tmp_path: Path) -> None:
    data = tmp_path / "data"
    source = tmp_path / "source"
    archive_dir = tmp_path / "archive"
    logs = tmp_path / "logs"
    source.mkdir()
    day = "20250401"
    destination = data / day / f"{day}_0930_watch.m4a"
    source_audio = source / f"{day} 093000-AA11.m4a"
    write_file(destination, b"audio")
    write_file(source_audio, b"audio")
    write_sync_manifest(data / day, source_audio, destination)
    archive.archive_day(data, day, archive_dir, dry_run=False)
    write_file(archive_dir / day / destination.name, b"tampered")

    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        logs,
        dry_run=True,
        now=datetime(2026, 6, 7),
    )

    assert summary["local_audio_pruned"] == []
    assert summary["voice_memos_cleanup_candidates"] == []


def test_late_same_minute_recording_extends_archive_and_proof_chain(tmp_path: Path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    source.mkdir()
    day = "20250401"
    first = source / f"{day} 093010-AAAA1111.m4a"
    second = source / f"{day} 093045-BBBB2222.m4a"
    first.write_bytes(b"first-audio")

    sync.sync_voice_memos(source, data, dry_run=False)
    archive.archive_day(data, day, archive_dir, dry_run=False)
    second.write_bytes(b"second-audio")
    sync.sync_voice_memos(source, data, dry_run=False)
    second_archive = archive.archive_day(data, day, archive_dir, dry_run=False)
    candidates = archive.voice_memos_cleanup_candidates(
        source,
        archive_dir,
        hot_days=30,
        now=datetime(2026, 6, 7),
    )

    assert second_archive["status"] == "verified"
    assert archive.archive_verified(archive_dir, day) is True
    assert len(list((archive_dir / day).glob("*.m4a"))) == 2
    assert {item["source"] for item in candidates} == {str(first), str(second)}
    assert {item["proof"] for item in candidates} == {"sync-manifest"}


def test_empty_verified_manifest_cannot_authorize_retention(tmp_path: Path) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    source = tmp_path / "source"
    source.mkdir()
    audio = data / "20250401" / "20250401_0930_watch.m4a"
    write_file(audio, b"only-local-copy")
    day_dir = archive_dir / "20250401"
    write_file(
        day_dir / "archive_manifest.json",
        json.dumps({"status": "verified", "day": "20250401", "files": [], "total_bytes": 0}),
    )

    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        tmp_path / "logs",
        dry_run=False,
        now=datetime(2026, 6, 7),
    )

    assert archive.archive_verified(archive_dir, "20250401") is False
    assert audio.exists()
    assert summary["local_audio_pruned"] == []


def test_archive_manifest_destination_must_stay_inside_archive_day(tmp_path: Path) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    day = "20250401"
    local_audio = data / day / f"{day}_0930_watch.m4a"
    write_file(local_audio, b"local-audio")
    day_dir = archive_dir / day
    write_file(
        day_dir / "archive_manifest.json",
        json.dumps(
            {
                "status": "verified",
                "day": day,
                "files": [
                    {
                        "relative_path": local_audio.name,
                        "destination_path": str(local_audio),
                        "sha256": archive.sha256_file(local_audio),
                    }
                ],
            }
        ),
    )

    assert archive.archive_verified(archive_dir, day) is False


def test_retention_prunes_only_audio_individually_present_in_archive(tmp_path: Path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    source.mkdir()
    day = "20250401"
    first = source / f"{day} 093010-AAAA1111.m4a"
    second = source / f"{day} 093045-BBBB2222.m4a"
    first.write_bytes(b"first-audio")
    sync.sync_voice_memos(source, data, dry_run=False)
    archive.archive_day(data, day, archive_dir, dry_run=False)
    second.write_bytes(b"second-audio")
    sync.sync_voice_memos(source, data, dry_run=False)
    segments = data / day / ".asr_segments"
    write_file(segments / "clip" / "part.m4a", b"working")
    plan = sync.build_sync_plan(source, data)
    first_destination = Path(plan[0].destination)
    second_destination = Path(plan[1].destination)

    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        tmp_path / "logs",
        dry_run=False,
        now=datetime(2026, 6, 7),
    )

    assert not first_destination.exists()
    assert second_destination.exists()
    assert str(first_destination) in summary["local_audio_pruned"]
    assert summary["local_audio_kept"][0]["path"] == str(second_destination)
    assert segments.exists()
    assert summary["working_dirs_pruned"] == []


def test_cleanup_list_excludes_archive_deleted_in_same_retention_run(tmp_path: Path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    source.mkdir()
    day = "20240401"
    source_audio = source / f"{day} 093000-AAAA1111.m4a"
    source_audio.write_bytes(b"audio")
    sync.sync_voice_memos(source, data, dry_run=False)
    archive.archive_day(data, day, archive_dir, dry_run=False)

    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        tmp_path / "logs",
        dry_run=True,
        hot_days=30,
        cloud_days=365,
        now=datetime(2026, 6, 7),
    )

    assert str(archive_dir / day) in summary["cloud_archives_pruned"]
    assert summary["voice_memos_cleanup_candidates"] == []


def test_retention_rechecks_local_hash_immediately_before_unlink(tmp_path: Path, monkeypatch) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    source = tmp_path / "source"
    source.mkdir()
    day = "20250401"
    audio = data / day / f"{day}_0930_watch.m4a"
    write_file(audio, b"archived-version")
    archive.archive_day(data, day, archive_dir, dry_run=False)

    def replace_after_planning(*args, **kwargs):  # noqa: ANN002, ANN003
        audio.write_bytes(b"new-unarchived-version")
        return []

    monkeypatch.setattr(archive, "voice_memos_cleanup_candidates", replace_after_planning)
    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        tmp_path / "logs",
        dry_run=False,
        now=datetime(2026, 6, 7),
    )

    assert audio.read_bytes() == b"new-unarchived-version"
    assert summary["local_audio_pruned"] == []
    assert "audio hash changed before deletion" in summary["local_audio_kept"][-1]["reason"]


def test_retention_keeps_replacement_created_after_audio_quarantine(
    tmp_path: Path,
    monkeypatch,
) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    source = tmp_path / "source"
    source.mkdir()
    day = "20250401"
    audio = data / day / f"{day}_0930_watch.m4a"
    write_file(audio, b"archived-version")
    archive.archive_day(data, day, archive_dir, dry_run=False)
    original_hash_at = archive._sha256_file_at
    replacement_created = False

    def create_replacement_after_hash(directory_fd: int, name: str) -> str:
        nonlocal replacement_created
        result = original_hash_at(directory_fd, name)
        if name.startswith(archive.RETENTION_QUARANTINE_PREFIX) and not replacement_created:
            audio.write_bytes(b"new-unarchived-version")
            replacement_created = True
        return result

    monkeypatch.setattr(archive, "_sha256_file_at", create_replacement_after_hash)
    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        tmp_path / "logs",
        dry_run=False,
        cloud_days=10_000,
        now=datetime(2026, 6, 7),
    )

    assert replacement_created is True
    assert audio.read_bytes() == b"new-unarchived-version"
    assert summary["local_audio_pruned"] == []
    assert "replacement audio file appeared" in summary["local_audio_kept"][-1]["reason"]


def test_retention_binds_working_directory_to_planned_identity(
    tmp_path: Path,
    monkeypatch,
) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    source = tmp_path / "source"
    source.mkdir()
    day = "20250401"
    audio = data / day / f"{day}_0930_watch.m4a"
    segments = data / day / ".asr_segments"
    displaced = data / day / ".old_segments"
    write_file(audio, b"audio")
    write_file(segments / "clip" / "part.m4a", b"planned-working-data")
    archive.archive_day(data, day, archive_dir, dry_run=False)
    swapped = False

    def replace_after_planning(*args, **kwargs):  # noqa: ANN002, ANN003
        nonlocal swapped
        segments.rename(displaced)
        write_file(segments / "replacement" / "part.m4a", b"replacement-working-data")
        swapped = True
        return []

    monkeypatch.setattr(archive, "voice_memos_cleanup_candidates", replace_after_planning)
    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        tmp_path / "logs",
        dry_run=False,
        cloud_days=10_000,
        now=datetime(2026, 6, 7),
    )

    retained_contents = [
        path.read_bytes()
        for path in (data / day).rglob("*.m4a")
        if path.is_file()
    ]
    assert swapped is True
    assert b"replacement-working-data" in retained_contents
    assert b"planned-working-data" in retained_contents
    assert summary["working_dirs_pruned"] == []
    assert "candidate changed before deletion" in summary["working_dirs_kept"][-1]["reason"]


def test_retention_binds_cloud_archive_to_planned_identity(
    tmp_path: Path,
    monkeypatch,
) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    source = tmp_path / "source"
    source.mkdir()
    day = "20240401"
    audio = data / day / f"{day}_0930_watch.m4a"
    write_file(audio, b"audio")
    archive.archive_day(data, day, archive_dir, dry_run=False)
    displaced = tmp_path / "original-cloud-day"
    original_remove = archive._remove_entry_at
    swapped = False

    def swap_before_remove(
        parent_fd: int,
        name: str,
        expected_identity: tuple[int, int] | None = None,
    ) -> None:
        nonlocal swapped
        if name == day and expected_identity is not None and not swapped:
            (archive_dir / day).rename(displaced)
            write_file(archive_dir / day / "replacement.bin", b"replacement-cloud-data")
            swapped = True
        original_remove(parent_fd, name, expected_identity=expected_identity)

    monkeypatch.setattr(archive, "_remove_entry_at", swap_before_remove)
    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        tmp_path / "logs",
        dry_run=False,
        cloud_days=365,
        now=datetime(2026, 6, 7),
    )

    retained_replacements = [
        path
        for path in archive_dir.rglob("replacement.bin")
        if path.read_bytes() == b"replacement-cloud-data"
    ]
    assert swapped is True
    assert displaced.exists()
    assert retained_replacements
    assert summary["cloud_archives_pruned"] == []
    assert "candidate changed before deletion" in summary["cloud_archives_kept"][-1]["reason"]


def test_retention_restores_audio_when_quarantine_purge_fails(
    tmp_path: Path,
    monkeypatch,
) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    source = tmp_path / "source"
    source.mkdir()
    day = "20250401"
    audio = data / day / f"{day}_0930_watch.m4a"
    write_file(audio, b"archived-version")
    archive.archive_day(data, day, archive_dir, dry_run=False)

    def fail_purge(parent_fd: int, name: str) -> None:
        raise OSError("simulated purge failure")

    monkeypatch.setattr(archive, "_purge_entry_at", fail_purge)
    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        tmp_path / "logs",
        dry_run=False,
        cloud_days=10_000,
        now=datetime(2026, 6, 7),
    )

    assert audio.read_bytes() == b"archived-version"
    assert not list((data / day).glob(f"{archive.RETENTION_QUARANTINE_PREFIX}*"))
    assert summary["local_audio_pruned"] == []
    assert "simulated purge failure" in summary["local_audio_kept"][-1]["reason"]


def test_unmanifested_archive_file_blocks_whole_day_cloud_deletion(tmp_path: Path) -> None:
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    source = tmp_path / "source"
    source.mkdir()
    day = "20240401"
    audio = data / day / f"{day}_0930_watch.m4a"
    write_file(audio, b"audio")
    archive.archive_day(data, day, archive_dir, dry_run=False)
    write_file(archive_dir / day / "unmanifested.bin", b"must-not-delete")

    summary = archive.run_retention(
        data,
        source,
        archive_dir,
        tmp_path / "logs",
        dry_run=False,
        cloud_days=365,
        now=datetime(2026, 6, 7),
    )

    assert archive_dir.joinpath(day, "unmanifested.bin").exists()
    assert str(archive_dir / day) not in summary["cloud_archives_pruned"]
    assert audio.exists()

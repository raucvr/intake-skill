from __future__ import annotations

import hashlib
import importlib
import json
import os
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import pytest


sync = importlib.import_module("intake_skill.sync")


def write_recording(path: Path, stamp: datetime) -> None:
    path.write_bytes(b"fake-audio")
    timestamp = stamp.timestamp()
    os.utime(path, (timestamp, timestamp))


def test_sync_dry_run_plans_without_writing(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    write_recording(source / "memo.m4a", datetime(2026, 5, 12, 9, 30))

    summary = sync.sync_voice_memos(source, data, dry_run=True)

    assert summary["counts"]["copy"] == 1
    destination = data / "20260512" / "20260512_0930_watch.m4a"
    assert not destination.exists()


def test_sync_is_idempotent_when_destination_exists(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    write_recording(source / "memo.m4a", datetime(2026, 5, 12, 9, 30))

    first = sync.sync_voice_memos(source, data, dry_run=False)
    second = sync.sync_voice_memos(source, data, dry_run=False)

    assert first["counts"]["copy"] == 1
    assert second["counts"]["skip"] == 1
    assert sync.build_sync_plan(source, data)[0].action == "skip"


def test_sync_date_filter_limits_plan_to_one_day(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    write_recording(source / "may12.m4a", datetime(2026, 5, 12, 9, 30))
    write_recording(source / "may13.m4a", datetime(2026, 5, 13, 9, 30))

    summary = sync.sync_voice_memos(source, data, dry_run=True, day="20260512")

    assert summary["day"] == "20260512"
    assert summary["counts"]["copy"] == 1
    assert len(summary["items"]) == 1
    assert "may12.m4a" in summary["items"][0]["source"]
    assert "may13.m4a" not in summary["items"][0]["source"]


def test_sync_prefers_voice_memos_filename_timestamp(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    audio = source / "20260607 103111-C415E273.m4a"
    write_recording(audio, datetime(2026, 6, 7, 19, 32))

    summary = sync.sync_voice_memos(source, data, dry_run=True, day="20260607")

    assert summary["counts"]["copy"] == 1
    assert summary["items"][0]["destination"].endswith("data/20260607/20260607_1031_watch.m4a")


def test_sync_orders_voice_memos_by_recording_timestamp(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    later = source / "20260607 182408-B08AE112.m4a"
    earlier = source / "20260607 111745-11CF1950.m4a"
    write_recording(later, datetime(2026, 6, 7, 19, 35))
    write_recording(earlier, datetime(2026, 6, 7, 19, 39))

    summary = sync.sync_voice_memos(source, data, dry_run=True, day="20260607")

    assert [Path(item["destination"]).name for item in summary["items"]] == [
        "20260607_1117_watch.m4a",
        "20260607_1824_watch.m4a",
    ]


def test_same_minute_sources_keep_distinct_destinations_on_rerun(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    first = source / "20260512 093010-AAAA1111.m4a"
    second = source / "20260512 093045-BBBB2222.m4a"
    first.write_bytes(b"first-audio")
    second.write_bytes(b"second-audio")

    sync.sync_voice_memos(source, data, dry_run=False)
    rerun = sync.build_sync_plan(source, data)

    names = [Path(item.destination).name for item in rerun]
    assert names[0] == "20260512_0930_watch.m4a"
    assert names[1].startswith("20260512_093045_")
    assert names[1].endswith("_watch.m4a")
    assert len({item.destination for item in rerun}) == 2
    assert all(item.action == "skip" for item in rerun)


def test_missing_collision_fallback_is_rebuilt_without_touching_first(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    first = source / "20260512 093010-AAAA1111.m4a"
    second = source / "20260512 093045-BBBB2222.m4a"
    first.write_bytes(b"first-audio")
    second.write_bytes(b"second-audio")
    sync.sync_voice_memos(source, data, dry_run=False)
    plan = sync.build_sync_plan(source, data)
    first_destination = Path(plan[0].destination)
    second_destination = Path(plan[1].destination)
    first_before = first_destination.read_bytes()
    second_destination.unlink()

    summary = sync.sync_voice_memos(source, data, dry_run=False)

    assert summary["counts"] == {"copy": 1, "convert": 0, "skip": 1}
    assert first_destination.read_bytes() == first_before
    assert second_destination.read_bytes() == b"second-audio"


def test_late_arriving_earlier_recording_reassigns_without_loss(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    later = source / "20260512 093045-BBBB2222.m4a"
    later.write_bytes(b"later-audio")
    sync.sync_voice_memos(source, data, dry_run=False)
    earlier = source / "20260512 093010-AAAA1111.m4a"
    earlier.write_bytes(b"earlier-audio")

    summary = sync.sync_voice_memos(source, data, dry_run=False)
    plan = sync.build_sync_plan(source, data)

    assert summary["counts"]["copy"] == 1
    assert summary["counts"]["skip"] == 1
    by_source = {Path(item.source).name: Path(item.destination) for item in plan}
    assert by_source[earlier.name].read_bytes() == b"earlier-audio"
    assert by_source[later.name].read_bytes() == b"later-audio"
    assert by_source[later.name].name == "20260512_0930_watch.m4a"


def test_same_size_stale_destination_is_rebuilt(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    recording = source / "memo.m4a"
    write_recording(recording, datetime(2026, 5, 12, 9, 30))
    destination = data / "20260512" / "20260512_0930_watch.m4a"
    sync.sync_voice_memos(source, data, dry_run=False)
    destination.write_bytes(b"wrong-data")

    summary = sync.sync_voice_memos(source, data, dry_run=False)

    assert summary["items"][0]["action"] == "copy"
    assert "rebuilding stale copy" in summary["items"][0]["reason"]
    assert destination.read_bytes() == recording.read_bytes()


def test_sync_rebuilds_truncated_destination(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    recording = source / "memo.m4a"
    write_recording(recording, datetime(2026, 5, 12, 9, 30))
    destination = data / "20260512" / "20260512_0930_watch.m4a"
    sync.sync_voice_memos(source, data, dry_run=False)
    destination.write_bytes(b"fak")

    summary = sync.sync_voice_memos(source, data, dry_run=False)

    item = summary["items"][0]
    assert item["action"] == "copy"
    assert "rebuilding truncated copy" in item["reason"]
    assert destination.stat().st_size == recording.stat().st_size
    assert destination.read_bytes() == recording.read_bytes()


def test_sync_never_overwrites_an_unowned_legacy_destination(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    recording = source / "memo.m4a"
    write_recording(recording, datetime(2026, 5, 12, 9, 30))
    legacy = data / "20260512" / "20260512_0930_watch.m4a"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"irreplaceable-legacy-audio")

    summary = sync.sync_voice_memos(source, data, dry_run=False)
    destination = Path(summary["items"][0]["destination"])

    assert legacy.read_bytes() == b"irreplaceable-legacy-audio"
    assert destination != legacy
    assert destination.read_bytes() == recording.read_bytes()


def test_sync_manifest_cannot_redirect_audio_into_a_report(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    recording = source / "20260512 093010-AAAA1111.m4a"
    recording.write_bytes(b"private-audio")
    day_dir = data / "20260512"
    day_dir.mkdir(parents=True)
    report = day_dir / "daily_20260512.md"
    report.write_text("# irreplaceable report\n", encoding="utf-8")
    (day_dir / sync.SYNC_MANIFEST).write_text(
        json.dumps(
            {
                "day": "20260512",
                "sources": {
                    "voice-memo:aaaa1111": {
                        "destination": report.name,
                        "status": "pending",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="unsafe sync destination name"):
        sync.sync_voice_memos(source, data, dry_run=False)

    assert report.read_text(encoding="utf-8") == "# irreplaceable report\n"


def test_sync_manifest_destination_must_belong_to_its_source(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    recording = source / "20260512 093010-AAAA1111.m4a"
    recording.write_bytes(b"private-audio")
    day_dir = data / "20260512"
    day_dir.mkdir(parents=True)
    victim = day_dir / "20260512_1200_watch.m4a"
    victim.write_bytes(b"other-recording")
    (day_dir / sync.SYNC_MANIFEST).write_text(
        json.dumps(
            {
                "day": "20260512",
                "sources": {
                    "voice-memo:aaaa1111": {
                        "destination": victim.name,
                        "status": "pending",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="not derived from its source identity"):
        sync.sync_voice_memos(source, data, dry_run=False)

    assert victim.read_bytes() == b"other-recording"


def test_sync_refuses_a_symlink_day_directory(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    external = tmp_path / "external-day"
    source.mkdir()
    data.mkdir()
    external.mkdir()
    recording = source / "20260512 093010-AAAA1111.m4a"
    recording.write_bytes(b"private-audio")
    external_report = external / "daily_20260512.md"
    external_report.write_text("# external report\n", encoding="utf-8")
    (data / "20260512").symlink_to(external, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink day directory"):
        sync.sync_voice_memos(source, data, dry_run=False)

    assert external_report.read_text(encoding="utf-8") == "# external report\n"
    assert not list(external.glob("*.m4a"))


def test_sync_publish_stays_bound_to_open_day_if_path_is_swapped(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    external = tmp_path / "external-day"
    backup = tmp_path / "original-day"
    source.mkdir()
    external.mkdir()
    recording = source / "20260512 093010-AAAA1111.m4a"
    recording.write_bytes(b"initial-audio")
    sync.sync_voice_memos(source, data, dry_run=False)
    day_dir = data / "20260512"
    destination_name = "20260512_0930_watch.m4a"
    recording.write_bytes(b"planned-new-audio")
    (external / destination_name).write_bytes(b"external-must-survive")
    original_link = sync.os.link
    swapped = False

    def swapping_link(src, dst, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        nonlocal swapped
        if not swapped and dst == destination_name and kwargs.get("dst_dir_fd") is not None:
            day_dir.rename(backup)
            day_dir.symlink_to(external, target_is_directory=True)
            swapped = True
        return original_link(src, dst, *args, **kwargs)

    monkeypatch.setattr(sync.os, "link", swapping_link)

    with pytest.raises(ValueError, match="symlink day directory"):
        sync.sync_voice_memos(source, data, dry_run=False)

    assert swapped is True
    assert (external / destination_name).read_bytes() == b"external-must-survive"
    assert (backup / destination_name).read_bytes() == b"planned-new-audio"


def test_sync_never_overwrites_a_destination_created_during_publish(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    recording = source / "20260512 093010-AAAA1111.m4a"
    recording.write_bytes(b"private-audio")
    destination = data / "20260512" / "20260512_0930_watch.m4a"
    original_fsync = sync._fsync_file
    created = False

    def create_concurrent_destination(path: Path) -> None:
        nonlocal created
        original_fsync(path)
        if not created and sync.SYNC_STAGING_DIR in path.parts:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b"irreplaceable-concurrent-file")
            created = True

    monkeypatch.setattr(sync, "_fsync_file", create_concurrent_destination)

    with pytest.raises(RuntimeError, match="appeared before publication"):
        sync.sync_voice_memos(source, data, dry_run=False)

    assert created is True
    assert destination.read_bytes() == b"irreplaceable-concurrent-file"


def test_sync_never_overwrites_an_owned_destination_changed_during_rebuild(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    recording = source / "20260512 093010-AAAA1111.m4a"
    recording.write_bytes(b"initial-audio")
    sync.sync_voice_memos(source, data, dry_run=False)
    destination = data / "20260512" / "20260512_0930_watch.m4a"
    recording.write_bytes(b"planned-new-audio")
    original_fsync = sync._fsync_file
    changed = False

    def change_owned_destination(path: Path) -> None:
        nonlocal changed
        original_fsync(path)
        if not changed and sync.SYNC_STAGING_DIR in path.parts:
            destination.write_bytes(b"concurrent-new-audio")
            changed = True

    monkeypatch.setattr(sync, "_fsync_file", change_owned_destination)

    with pytest.raises(RuntimeError, match="changed before replacement"):
        sync.sync_voice_memos(source, data, dry_run=False)

    assert changed is True
    assert destination.read_bytes() == b"concurrent-new-audio"


def test_sync_interrupted_copy_leaves_no_partial_destination(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    write_recording(source / "memo.m4a", datetime(2026, 5, 12, 9, 30))

    def exploding_copy(src: Path, destination_fd: int) -> tuple[int, str]:
        os.write(destination_fd, b"fa")
        raise RuntimeError("interrupted mid-copy")

    monkeypatch.setattr(sync, "_copy_source_to_descriptor", exploding_copy)

    with pytest.raises(RuntimeError, match="interrupted mid-copy"):
        sync.sync_voice_memos(source, data, dry_run=False)

    day_dir = data / "20260512"
    assert not list(day_dir.glob("*.m4a"))
    assert not list(day_dir.glob(".*.tmp.*"))
    assert (day_dir / "sync_manifest.json").exists()
    assert sync.build_sync_plan(source, data)[0].action == "copy"


def test_sync_cleanup_failure_does_not_mask_sync_error(tmp_path, monkeypatch, capsys) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    write_recording(source / "memo.m4a", datetime(2026, 5, 12, 9, 30))

    def exploding_copy(src: Path, destination_fd: int) -> tuple[int, str]:
        raise RuntimeError("interrupted mid-copy")

    original_cleanup = sync._remove_stale_sync_staging
    cleanup_calls = {"count": 0}

    def flaky_cleanup(data_dir: Path) -> None:
        cleanup_calls["count"] += 1
        if cleanup_calls["count"] > 1:
            raise RuntimeError("cleanup exploded")
        original_cleanup(data_dir)

    monkeypatch.setattr(sync, "_copy_source_to_descriptor", exploding_copy)
    monkeypatch.setattr(sync, "_remove_stale_sync_staging", flaky_cleanup)

    with pytest.raises(RuntimeError, match="interrupted mid-copy"):
        sync.sync_voice_memos(source, data, dry_run=False)

    assert "cleanup exploded" in capsys.readouterr().err


def test_sync_cleanup_failure_alone_only_warns(tmp_path, monkeypatch, capsys) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    write_recording(source / "memo.m4a", datetime(2026, 5, 12, 9, 30))

    original_cleanup = sync._remove_stale_sync_staging
    cleanup_calls = {"count": 0}

    def flaky_cleanup(data_dir: Path) -> None:
        cleanup_calls["count"] += 1
        if cleanup_calls["count"] > 1:
            raise RuntimeError("cleanup exploded")
        original_cleanup(data_dir)

    monkeypatch.setattr(sync, "_remove_stale_sync_staging", flaky_cleanup)

    summary = sync.sync_voice_memos(source, data, dry_run=False)

    assert summary["counts"]["copy"] == 1
    assert (data / "20260512" / "20260512_0930_watch.m4a").exists()
    assert "cleanup exploded" in capsys.readouterr().err


def test_sync_copy_verifies_size_before_publishing(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    write_recording(source / "memo.m4a", datetime(2026, 5, 12, 9, 30))

    def truncating_copy(src: Path, destination_fd: int) -> tuple[int, str]:
        os.write(destination_fd, b"fa")
        return 2, hashlib.sha256(b"fa").hexdigest()

    monkeypatch.setattr(sync, "_copy_source_to_descriptor", truncating_copy)

    with pytest.raises(RuntimeError, match="sync copy wrote 2 bytes"):
        sync.sync_voice_memos(source, data, dry_run=False)

    destination = data / "20260512" / "20260512_0930_watch.m4a"
    assert not destination.exists()


def test_three_recordings_at_exact_same_second_have_stable_names(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    recordings = [
        source / f"20260512 093010-{recording_id}.m4a"
        for recording_id in ("AAAA1111", "BBBB2222", "CCCC3333")
    ]
    for index, recording in enumerate(recordings):
        recording.write_bytes(f"audio-{index}".encode())

    sync.sync_voice_memos(source, data, dry_run=False)
    first_plan = sync.build_sync_plan(source, data)
    second_plan = sync.build_sync_plan(source, data)

    first_names = [Path(item.destination).name for item in first_plan]
    assert first_names == [Path(item.destination).name for item in second_plan]
    assert len(set(first_names)) == 3
    assert first_names[0] == "20260512_0930_watch.m4a"
    assert all(item.action == "skip" for item in second_plan)


def test_voice_memo_copies_with_suffixes_use_path_based_ownership(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    first = source / "20260512 093045-SAMEID_copy.m4a"
    second = source / "20260512 093045-SAMEID_other.m4a"
    first.write_bytes(b"first")
    second.write_bytes(b"second")

    sync.sync_voice_memos(source, data, dry_run=False)
    plan = sync.build_sync_plan(source, data)

    assert len({item.source_id for item in plan}) == 2
    assert len({item.destination for item in plan}) == 2
    assert {Path(item.destination).read_bytes() for item in plan} == {b"first", b"second"}


def test_exact_duplicate_voice_memo_ids_fail_closed(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    first = source / "one" / "20260512 093045-SAMEID.m4a"
    second = source / "two" / "20260512 093045-SAMEID.m4a"
    first.parent.mkdir(parents=True)
    second.parent.mkdir(parents=True)
    first.write_bytes(b"first")
    second.write_bytes(b"second")

    with pytest.raises(ValueError, match="same sync identity"):
        sync.sync_voice_memos(source, data, dry_run=False)

    assert not list(data.glob("**/*.m4a"))


def test_qta_crash_after_publish_reuses_reserved_destination(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    recording = source / "20260512 093010-AAAA1111.qta"
    recording.write_bytes(b"qta-source")
    original_record_completed = sync._record_completed_sync

    def fake_convert(
        src: Path,
        destination: Path,
        expected_source_hash: str | None = None,
        expected_destination_hash: str | None = None,
    ) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"valid-converted-audio")

    monkeypatch.setattr(sync, "convert_qta_to_m4a", fake_convert)
    monkeypatch.setattr(sync, "audio_stream_duration_seconds", lambda path: 1.0)
    monkeypatch.setattr(
        sync,
        "_record_completed_sync",
        lambda data_dir, item: (_ for _ in ()).throw(RuntimeError("crash before manifest commit")),
    )

    with pytest.raises(RuntimeError, match="crash before manifest commit"):
        sync.sync_voice_memos(source, data, dry_run=False)

    first_plan = sync.build_sync_plan(source, data)
    published = Path(first_plan[0].destination)
    assert first_plan[0].action == "convert"
    assert len(list((data / "20260512").glob("*.m4a"))) == 1

    monkeypatch.setattr(sync, "_record_completed_sync", original_record_completed)
    sync.sync_voice_memos(source, data, dry_run=False)
    final_plan = sync.build_sync_plan(source, data)

    assert Path(final_plan[0].destination) == published
    assert final_plan[0].action == "skip"
    assert len(list((data / "20260512").glob("*.m4a"))) == 1


def test_late_arriving_later_recording_does_not_move_existing_owner(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    earlier = source / "20260512 093010-AAAA1111.m4a"
    earlier.write_bytes(b"earlier")
    sync.sync_voice_memos(source, data, dry_run=False)
    original = data / "20260512" / "20260512_0930_watch.m4a"
    original_hash = sync.sha256_file(original)
    later = source / "20260512 093045-BBBB2222.m4a"
    later.write_bytes(b"later")

    summary = sync.sync_voice_memos(source, data, dry_run=False)
    plan = sync.build_sync_plan(source, data)

    assert summary["counts"] == {"copy": 1, "convert": 0, "skip": 1}
    assert sync.sha256_file(original) == original_hash
    assert Path(plan[0].destination) == original
    assert Path(plan[1].destination).read_bytes() == b"later"


def test_collision_copy_interruption_cleans_only_its_temp_and_recovers(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    first = source / "20260512 093010-AAAA1111.m4a"
    second = source / "20260512 093045-BBBB2222.m4a"
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    original_copy = sync._copy_source_to_descriptor

    def fail_second_copy(src: Path, destination_fd: int) -> tuple[int, str]:
        if Path(src) == second:
            os.write(destination_fd, b"partial")
            raise OSError("collision copy interrupted")
        return original_copy(src, destination_fd)

    monkeypatch.setattr(sync, "_copy_source_to_descriptor", fail_second_copy)
    with pytest.raises(OSError, match="collision copy interrupted"):
        sync.sync_voice_memos(source, data, dry_run=False)

    assert not list((data / "20260512").glob(".*.tmp.*"))
    monkeypatch.setattr(sync, "_copy_source_to_descriptor", original_copy)
    summary = sync.sync_voice_memos(source, data, dry_run=False)
    assert summary["counts"] == {"copy": 1, "convert": 0, "skip": 1}
    assert {path.read_bytes() for path in (data / "20260512").glob("*.m4a")} == {b"first", b"second"}


def test_qta_destination_requires_manifest_hash_and_media_validation(tmp_path, monkeypatch) -> None:
    source = tmp_path / "20260512 093010-AAAA1111.qta"
    destination = tmp_path / "converted.m4a"
    source.write_bytes(b"qta-source")
    destination.write_bytes(b"nonempty-but-invalid")
    entry = {
        "status": "complete",
        "source_sha256": sync.sha256_file(source),
        "destination_sha256": sync.sha256_file(destination),
    }
    monkeypatch.setattr(sync, "audio_stream_duration_seconds", lambda path: None)

    assert sync.destination_complete(source, destination, manifest_entry=entry) is False


def test_qta_destination_rejects_duration_mismatch(tmp_path, monkeypatch) -> None:
    source = tmp_path / "20260512 093010-AAAA1111.qta"
    destination = tmp_path / "converted.m4a"
    source.write_bytes(b"qta-source")
    destination.write_bytes(b"truncated-audio")
    entry = {
        "status": "complete",
        "source_sha256": sync.sha256_file(source),
        "destination_sha256": sync.sha256_file(destination),
    }
    monkeypatch.setattr(
        sync,
        "audio_stream_duration_seconds",
        lambda path: 100.0 if path == source else 8.0,
    )

    assert sync.destination_complete(source, destination, manifest_entry=entry) is False


def test_qta_destination_rejects_nearly_empty_short_conversion(tmp_path, monkeypatch) -> None:
    source = tmp_path / "20260512 093010-AAAA1111.qta"
    destination = tmp_path / "converted.m4a"
    source.write_bytes(b"short-qta-source")
    destination.write_bytes(b"nearly-empty-audio")
    entry = {
        "status": "complete",
        "source_sha256": sync.sha256_file(source),
        "destination_sha256": sync.sha256_file(destination),
    }
    monkeypatch.setattr(
        sync,
        "audio_stream_duration_seconds",
        lambda path: 1.0 if path == source else 0.01,
    )

    assert sync.destination_complete(source, destination, manifest_entry=entry) is False


def test_qta_conversion_selects_audio_and_rejects_ffmpeg_errors(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source" / "20260512 093010-AAAA1111.qta"
    destination = tmp_path / "data" / "20260512" / "converted.m4a"
    source.parent.mkdir()
    source.write_bytes(b"qta-source")
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):  # noqa: ANN001
        commands.append(command)
        os.write(kwargs["stdout"], b"converted-audio")

        class Result:
            returncode = 0
            stdout = ""
            stderr = ""

        return Result()

    monkeypatch.setattr(sync.shutil, "which", lambda name: "/usr/local/bin/ffmpeg")
    monkeypatch.setattr(sync.subprocess, "run", fake_run)
    monkeypatch.setattr(sync, "audio_stream_duration_seconds", lambda path: 60.0)

    sync.convert_qta_to_m4a(source, destination, expected_source_hash=sync.sha256_file(source))

    assert destination.read_bytes() == b"converted-audio"
    assert "-xerror" in commands[0]
    assert commands[0][commands[0].index("-map") + 1] == "0:a:0"
    assert "-vn" in commands[0]
    assert commands[0][-1] == "pipe:1"


def test_matching_legacy_destination_is_adopted_into_manifest(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    recording = source / "memo.m4a"
    write_recording(recording, datetime(2026, 5, 12, 9, 30))
    legacy = data / "20260512" / "20260512_0930_watch.m4a"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(recording.read_bytes())

    summary = sync.sync_voice_memos(source, data, dry_run=False)
    manifest = sync.read_sync_manifest(data, "20260512")

    assert summary["counts"]["skip"] == 1
    sources = manifest["sources"]
    assert isinstance(sources, dict)
    assert len(sources) == 1
    assert next(iter(sources.values()))["destination"] == legacy.name


def test_source_drift_during_copy_keeps_previous_destination(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    recording = source / "memo.m4a"
    write_recording(recording, datetime(2026, 5, 12, 9, 30))
    sync.sync_voice_memos(source, data, dry_run=False)
    destination = data / "20260512" / "20260512_0930_watch.m4a"
    original_destination = destination.read_bytes()
    recording.write_bytes(b"planned-new-audio")
    original_copy = sync._copy_source_to_descriptor

    def drifting_copy(src: Path, destination_fd: int) -> tuple[int, str]:
        result = original_copy(src, destination_fd)
        recording.write_bytes(b"changed-during-copy")
        return result

    monkeypatch.setattr(sync, "_copy_source_to_descriptor", drifting_copy)

    with pytest.raises(RuntimeError, match="source changed while it was being copied"):
        sync.sync_voice_memos(source, data, dry_run=False)

    assert destination.read_bytes() == original_destination


def test_sync_staging_symlink_swap_cannot_overwrite_external_file(
    tmp_path,
    monkeypatch,
) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    external = tmp_path / "external.txt"
    source.mkdir()
    recording = source / "20260512 093010-AAAA1111.m4a"
    recording.write_bytes(b"voice-secret")
    external.write_bytes(b"keep")
    original_open_staging = sync._open_sync_staging_file
    swapped = False

    @contextmanager
    def swap_staging_entry(destination: Path):
        nonlocal swapped
        with original_open_staging(destination) as staged:
            temporary = staged[0]
            temporary.unlink()
            temporary.symlink_to(external)
            swapped = True
            yield staged

    monkeypatch.setattr(sync, "_open_sync_staging_file", swap_staging_entry)

    with pytest.raises(RuntimeError, match="unsafe sync staging file|staging file changed"):
        sync.sync_voice_memos(source, data, dry_run=False)

    assert swapped is True
    assert external.read_bytes() == b"keep"
    assert not list((data / "20260512").glob("*.m4a"))


def test_source_drift_during_temp_fsync_keeps_previous_destination(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    recording = source / "memo.m4a"
    write_recording(recording, datetime(2026, 5, 12, 9, 30))
    sync.sync_voice_memos(source, data, dry_run=False)
    destination = data / "20260512" / "20260512_0930_watch.m4a"
    original_destination = destination.read_bytes()
    recording.write_bytes(b"planned-new-audio")
    original_fsync = sync._fsync_file
    changed = False

    def drifting_fsync(path: Path) -> None:
        nonlocal changed
        original_fsync(path)
        if not changed and sync.SYNC_STAGING_DIR in path.parts:
            changed = True
            recording.write_bytes(b"changed-after-temp-fsync")

    monkeypatch.setattr(sync, "_fsync_file", drifting_fsync)

    with pytest.raises(RuntimeError, match="source changed"):
        sync.sync_voice_memos(source, data, dry_run=False)

    assert changed is True
    assert destination.read_bytes() == original_destination


def test_sync_cleans_stale_external_staging_before_work(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    write_recording(source / "memo.m4a", datetime(2026, 5, 12, 9, 30))
    stale = data / sync.SYNC_STAGING_DIR / "20260512" / ".recording.m4a.tmp.123.456"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"partial-private-audio")

    sync.sync_voice_memos(source, data, dry_run=False)

    assert not stale.exists()
    assert not (data / sync.SYNC_STAGING_DIR).exists()


def test_discover_voice_memos_reports_unreadable_source(monkeypatch, tmp_path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    original_iterdir = Path.iterdir

    def fake_iterdir(path: Path):
        if path == source:
            raise PermissionError("Operation not permitted")
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", fake_iterdir)

    with pytest.raises(PermissionError, match="Grant Full Disk Access"):
        sync.discover_voice_memos(source)


def test_refresh_voice_memos_source_opens_default_app(monkeypatch, tmp_path) -> None:
    source = tmp_path / "Library" / "Group Containers" / "group.com.apple.VoiceMemos.shared" / "Recordings"
    app = tmp_path / "VoiceMemos.app"
    app.mkdir(parents=True)
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(command)

        class Result:
            returncode = 0
            stdout = ""
            stderr = ""

        return Result()

    monkeypatch.setattr(sync, "VOICE_MEMOS_APP_PATH", app)
    monkeypatch.setattr(sync.subprocess, "run", fake_run)
    monkeypatch.setattr(sync.time, "sleep", lambda seconds: None)

    summary = sync.refresh_voice_memos_source(source, wait_seconds=3)

    assert summary == {"command": "refresh-source", "status": "opened", "wait_seconds": 3}
    assert calls == [["open", str(app)]]


def test_refresh_voice_memos_source_skips_non_default_source(tmp_path) -> None:
    summary = sync.refresh_voice_memos_source(tmp_path / "source", wait_seconds=0)

    assert summary["status"] == "skipped"
    assert summary["reason"] == "non-default source"

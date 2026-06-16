from __future__ import annotations

import importlib
import os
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

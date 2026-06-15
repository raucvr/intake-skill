from __future__ import annotations

import importlib
import json
import os
from datetime import datetime, timedelta


cli = importlib.import_module("intake_skill.cli")
scheduler = importlib.import_module("intake_skill.scheduler")


def test_run_day_syncs_and_generates_mock_artifacts(tmp_path, capsys) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    audio = source / "memo.m4a"
    audio.write_bytes(b"fake-audio")
    stamp = datetime(2026, 5, 12, 9, 30).timestamp()
    os.utime(audio, (stamp, stamp))
    other_audio = source / "other-day.m4a"
    other_audio.write_bytes(b"fake-audio")
    other_stamp = datetime(2026, 5, 13, 9, 30).timestamp()
    os.utime(other_audio, (other_stamp, other_stamp))

    code = cli.main([
        "run-day",
        "--date",
        "20260512",
        "--source",
        str(source),
        "--data-dir",
        str(data),
        "--repo-root",
        str(tmp_path),
        "--asr-engine",
        "mock",
        "--asr-language",
        "Japanese",
        "--postprocess-engine",
        "mock",
        "--mock-text",
        "Run-day controlled mock text.",
    ])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "run-day"
    day_dir = data / "20260512"
    assert (day_dir / "20260512_0930_watch.m4a").exists()
    assert (day_dir / "transcript_20260512.csv").exists()
    assert (day_dir / "transcript_20260512.meta.json").exists()
    assert (day_dir / "daily_20260512.md").exists()
    assert not (data / "20260513").exists()
    assert "Run-day controlled mock text" in (day_dir / "transcript_20260512.csv").read_text(encoding="utf-8")
    metadata = json.loads((day_dir / "transcript_20260512.meta.json").read_text(encoding="utf-8"))
    assert metadata["language_mode"] == "Japanese"
    assert metadata["detected_languages"] == ["Japanese"]


def test_run_day_with_yesterday_skips_when_no_audio(tmp_path, capsys) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    source.mkdir()
    expected_day = (datetime.now() - timedelta(days=1)).strftime("%Y%m%d")

    code = cli.main([
        "run-day",
        "--date",
        "yesterday",
        "--source",
        str(source),
        "--data-dir",
        str(data),
        "--repo-root",
        str(tmp_path),
        "--asr-engine",
        "mock",
        "--postprocess-engine",
        "mock",
    ])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["day"] == expected_day
    assert payload["steps"][1]["status"] == "skipped"
    assert payload["steps"][1]["reason"] == "no audio files for day"
    assert not (data / expected_day / f"transcript_{expected_day}.csv").exists()
    assert not (data / expected_day / f"daily_{expected_day}.md").exists()


def test_run_day_reruns_existing_audio_when_sync_has_no_new_items(tmp_path, capsys) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    day_dir = data / "20260512"
    source.mkdir()
    day_dir.mkdir(parents=True)
    (day_dir / "20260512_0930_watch.m4a").write_bytes(b"fake-audio")

    code = cli.main([
        "run-day",
        "--date",
        "20260512",
        "--source",
        str(source),
        "--data-dir",
        str(data),
        "--repo-root",
        str(tmp_path),
        "--asr-engine",
        "mock",
        "--postprocess-engine",
        "mock",
        "--mock-text",
        "Existing audio was reprocessed.",
    ])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["steps"][0]["counts"] == {"copy": 0, "convert": 0, "skip": 0}
    assert payload["steps"][1]["command"] == "asr"
    assert payload["steps"][2]["command"] == "postprocess"
    assert "Existing audio was reprocessed." in (day_dir / "transcript_20260512.csv").read_text(encoding="utf-8")


def test_run_day_archives_and_applies_retention_after_success(tmp_path, capsys) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    source.mkdir()
    current = datetime.now().replace(hour=9, minute=30, second=0, microsecond=0)
    day = current.strftime("%Y%m%d")
    audio = source / "today.m4a"
    audio.write_bytes(b"fake-audio")
    os.utime(audio, (current.timestamp(), current.timestamp()))

    code = cli.main([
        "run-day",
        "--date",
        day,
        "--source",
        str(source),
        "--data-dir",
        str(data),
        "--archive-dir",
        str(archive_dir),
        "--repo-root",
        str(tmp_path),
        "--asr-engine",
        "mock",
        "--postprocess-engine",
        "mock",
    ])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["steps"][3]["command"] == "archive-day"
    assert payload["steps"][3]["status"] == "verified"
    assert payload["steps"][4]["command"] == "retention"
    assert payload["steps"][4]["status"] == "applied"
    assert (archive_dir / day / "archive_manifest.json").exists()
    assert (data / day / f"{day}_0930_watch.m4a").exists()


def test_run_day_does_not_archive_when_postprocess_fails(monkeypatch, tmp_path, capsys) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    archive_dir = tmp_path / "archive"
    source.mkdir()
    current = datetime.now().replace(hour=9, minute=30, second=0, microsecond=0)
    day = current.strftime("%Y%m%d")
    audio = source / "today.m4a"
    audio.write_bytes(b"fake-audio")
    os.utime(audio, (current.timestamp(), current.timestamp()))

    def fail_postprocess(*args, **kwargs):
        raise RuntimeError("postprocess failed")

    monkeypatch.setattr(scheduler, "run_postprocess", fail_postprocess)

    code = cli.main([
        "run-day",
        "--date",
        day,
        "--source",
        str(source),
        "--data-dir",
        str(data),
        "--archive-dir",
        str(archive_dir),
        "--repo-root",
        str(tmp_path),
        "--asr-engine",
        "mock",
        "--postprocess-engine",
        "mock",
    ])

    assert code == 1
    assert "postprocess failed" in capsys.readouterr().err
    assert not archive_dir.exists()


def test_make_sample_audio_fallback_creates_file(tmp_path, capsys) -> None:
    output = tmp_path / "sample.wav"
    code = cli.main(["make-sample-audio", "--output", str(output), "--seconds", "0.1", "--repo-root", str(tmp_path)])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "make-sample-audio"
    assert output.exists()
    assert output.stat().st_size > 0

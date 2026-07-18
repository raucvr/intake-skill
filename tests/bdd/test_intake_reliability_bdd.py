from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from intake_skill.archive import archive_day, run_retention
from intake_skill.cli import main as cli_main
from intake_skill.config import IntakeConfig
from intake_skill.scheduler import lock_path, scheduled_run
from intake_skill.sync import sync_voice_memos


scenarios("intake_reliability.feature")


RUN_NOW = datetime(2026, 5, 13, 9, 0, 0)
RETENTION_NOW = datetime(2026, 6, 8, 9, 0, 0)


def _run_catchup(ctx: dict[str, Any]) -> dict[str, Any]:
    return scheduled_run(
        ctx["config"],
        str(ctx.get("day", "20260512")),
        to_email="reader@example.com",
        from_email=None,
        token_path=Path(ctx["repo"]) / "token.json",
        asr_engine="mock",
        postprocess_engine="mock",
        mock_text="Synthetic acceptance transcript.",
        force=True,
        email_dry_run=True,
        now=RUN_NOW,
    )


# ---------------------------------------------------------------------------
# Givens
# ---------------------------------------------------------------------------


@given("a temporary intake workspace", target_fixture="ctx")
def temporary_workspace(tmp_path: Path, monkeypatch) -> dict[str, Any]:
    source = tmp_path / "source"
    data = tmp_path / "data"
    archive = tmp_path / "archive"
    repo = tmp_path / "repo"
    source.mkdir()
    repo.mkdir()
    monkeypatch.delenv("INTAKE_ARCHIVE_DIR", raising=False)
    monkeypatch.setattr("intake_skill.cli.launchd_status", lambda repo_root: {"installed": False, "loaded": False, "error": None})
    return {"source": source, "data": data, "archive": archive, "repo": repo, "config": IntakeConfig(source, data, repo, archive)}


@given(parsers.parse('a synthetic Voice Memo exists for day "{day}"'))
def synthetic_voice_memo(ctx: dict[str, Any], day: str) -> None:
    audio = Path(ctx["source"]) / "memo.m4a"
    audio.write_bytes(b"fake-audio")
    stamp = datetime.strptime(day + "093000", "%Y%m%d%H%M%S").timestamp()
    os.utime(audio, (stamp, stamp))
    ctx["day"] = day


@given(parsers.parse('a transcript exists for day "{day}"'))
def transcript_exists(ctx: dict[str, Any], day: str) -> None:
    day_dir = Path(ctx["data"]) / day
    day_dir.mkdir(parents=True)
    (day_dir / f"transcript_{day}.csv").write_text("speaker,content\n,hello world\n", encoding="utf-8")
    ctx["day"] = day


@given(parsers.parse('two Voice Memos recorded in the same minute of day "{day}"'))
def same_minute_voice_memos(ctx: dict[str, Any], day: str) -> None:
    first = Path(ctx["source"]) / f"{day} 213010-AAAA1111.m4a"
    second = Path(ctx["source"]) / f"{day} 213045-BBBB2222.m4a"
    first.write_bytes(b"first-audio")
    second.write_bytes(b"second-audio")
    ctx["day"] = day


@given(parsers.parse('a processed day with ASR working segments exists for day "{day}"'))
def processed_day_with_segments(ctx: dict[str, Any], day: str) -> None:
    day_dir = Path(ctx["data"]) / day
    segments = day_dir / ".asr_segments" / f"{day}_0930_watch"
    segments.mkdir(parents=True)
    (day_dir / f"{day}_0930_watch.m4a").write_bytes(b"audio")
    (segments / "segment_000.m4a").write_bytes(b"segment-audio")
    (day_dir / f"transcript_{day}.csv").write_text("speaker,content\n,hello\n", encoding="utf-8")
    (day_dir / f"daily_{day}.md").write_text("# Daily\n", encoding="utf-8")
    ctx["day"] = day


@given("an old local audio file with ASR working segments has a verified archive")
def old_audio_with_segments_and_verified_archive(ctx: dict[str, Any]) -> None:
    day = "20250401"
    day_dir = Path(ctx["data"]) / day
    segments = day_dir / ".asr_segments" / f"{day}_0930_watch"
    segments.mkdir(parents=True)
    (day_dir / f"{day}_0930_watch.m4a").write_bytes(b"audio")
    (segments / "segment_000.m4a").write_bytes(b"segment-audio")
    (day_dir / f"transcript_{day}.csv").write_text("speaker,content\n,hello\n", encoding="utf-8")
    archive_day(Path(ctx["data"]), day, Path(ctx["archive"]), dry_run=False)
    ctx["day"] = day


@given("an empty scheduler lock file exists")
def empty_scheduler_lock(ctx: dict[str, Any]) -> None:
    path = lock_path(Path(ctx["repo"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")


# ---------------------------------------------------------------------------
# Whens
# ---------------------------------------------------------------------------


@when("I sync the workspace")
def sync_workspace(ctx: dict[str, Any]) -> None:
    result = sync_voice_memos(Path(ctx["source"]), Path(ctx["data"]), dry_run=False)
    ctx.setdefault("sync_results", []).append(result)


@when("I sync the workspace again")
def sync_workspace_again(ctx: dict[str, Any]) -> None:
    sync_workspace(ctx)


@when("I apply retention in the workspace")
def apply_retention(ctx: dict[str, Any]) -> None:
    ctx["retention"] = run_retention(
        Path(ctx["data"]),
        Path(ctx["source"]),
        Path(ctx["archive"]),
        Path(ctx["repo"]) / "logs",
        dry_run=False,
        now=RETENTION_NOW,
    )


@when("I run the scheduler catch-up with the unlocked lock file")
def run_scheduler_with_unlocked_file(ctx: dict[str, Any]) -> None:
    try:
        ctx["scheduler_summary"] = _run_catchup(ctx)
        ctx["lock_error"] = None
    except RuntimeError as exc:
        ctx["lock_error"] = str(exc)


@when("I run the install-email-cron CLI dry-run")
def run_install_email_cron_cli(ctx: dict[str, Any], capsys) -> None:
    ctx["cli_code"] = cli_main(["install-email-cron", "--dry-run", "--to", "reader@example.com", "--repo-root", str(ctx["repo"])])
    ctx["cli_out"] = capsys.readouterr().out


@when(parsers.parse('I run the install-launchd CLI dry-run with postprocess engine "{engine}"'))
def run_install_launchd_cli(ctx: dict[str, Any], monkeypatch, capsys, engine: str) -> None:
    monkeypatch.setattr("intake_skill.launchd.read_current_crontab", lambda: "")
    ctx["cli_code"] = cli_main(
        ["install-launchd", "--dry-run", "--to", "reader@example.com", "--postprocess-engine", engine, "--repo-root", str(ctx["repo"])]
    )
    ctx["cli_out"] = capsys.readouterr().out


@when(parsers.parse('I archive day "{day}"'))
def archive_workspace_day(ctx: dict[str, Any], day: str) -> None:
    ctx["archive_summary"] = archive_day(Path(ctx["data"]), day, Path(ctx["archive"]), dry_run=False)


@when("a sync copy is interrupted midway")
def interrupted_sync_copy(ctx: dict[str, Any], monkeypatch) -> None:
    def failing_copy(source: Path, destination_fd: int) -> tuple[int, str]:
        os.write(destination_fd, b"truncated")
        raise OSError("simulated interrupted copy")

    with monkeypatch.context() as patcher:
        patcher.setattr("intake_skill.sync._copy_source_to_descriptor", failing_copy)
        with pytest.raises(OSError, match="simulated interrupted copy"):
            sync_voice_memos(Path(ctx["source"]), Path(ctx["data"]), dry_run=False)


@when("I run codex postprocessing with a stubbed Codex CLI that writes nothing")
def codex_stub_writes_nothing(ctx: dict[str, Any], monkeypatch) -> None:
    from intake_skill.postprocess import run_codex_postprocess

    monkeypatch.setattr("intake_skill.postprocess.subprocess.run", lambda *args, **kwargs: None)
    try:
        run_codex_postprocess(Path(ctx["data"]), str(ctx["day"]))
        ctx["codex_error"] = None
    except RuntimeError as exc:
        ctx["codex_error"] = str(exc)


@when(parsers.parse('I run the CLI with date "{date}"'))
def run_cli_with_date(ctx: dict[str, Any], capsys, date: str) -> None:
    ctx["cli_code"] = cli_main(
        ["sync", "--date", date, "--dry-run", "--source", str(ctx["source"]), "--data-dir", str(ctx["data"]), "--repo-root", str(ctx["repo"])]
    )
    ctx["cli_err"] = capsys.readouterr().err


# ---------------------------------------------------------------------------
# Thens
# ---------------------------------------------------------------------------


@then("the CLI reports a managed email cron plan")
def assert_email_cron_plan(ctx: dict[str, Any]) -> None:
    assert ctx["cli_code"] == 0
    payload = json.loads(ctx["cli_out"])
    assert payload["command"] == "install-email-cron"
    assert payload["dry_run"] is True
    assert payload["schedule_time"] == "08:00"


@then(parsers.parse('the LaunchAgent program arguments include postprocess engine "{engine}"'))
def assert_launchd_engine_forwarded(ctx: dict[str, Any], engine: str) -> None:
    assert ctx["cli_code"] == 0
    payload = json.loads(ctx["cli_out"])
    arguments = payload["program_arguments"]
    assert "--postprocess-engine" in arguments
    assert arguments[arguments.index("--postprocess-engine") + 1] == engine
    assert payload["postprocess_engine"] == engine


@then(parsers.parse('two distinct audio files exist for day "{day}"'))
def assert_two_distinct_audios(ctx: dict[str, Any], day: str) -> None:
    files = sorted((Path(ctx["data"]) / day).glob("*.m4a"))
    assert len(files) == 2
    assert files[0].read_bytes() != files[1].read_bytes()


@then("the later recording uses second-precision naming")
def assert_second_precision_naming(ctx: dict[str, Any]) -> None:
    day_dir = Path(ctx["data"]) / str(ctx["day"])
    assert (day_dir / "20260512_2130_watch.m4a").read_bytes() == b"first-audio"
    collision_files = list(day_dir.glob("20260512_213045_*_watch.m4a"))
    assert len(collision_files) == 1
    assert collision_files[0].read_bytes() == b"second-audio"


@then("both recordings skip because destinations exist")
def assert_both_recordings_skip(ctx: dict[str, Any]) -> None:
    second = ctx["sync_results"][-1]
    assert second["counts"]["skip"] == 2
    assert second["counts"]["copy"] == 0
    assert all(item["reason"] == "destination verified by source ownership" for item in second["items"])


@then("the archive manifest contains no ASR working segment entries")
def assert_manifest_excludes_segments(ctx: dict[str, Any]) -> None:
    manifest = (Path(ctx["archive"]) / str(ctx["day"]) / "archive_manifest.json").read_text(encoding="utf-8")
    assert ".asr_segments" not in manifest


@then("the archived day folder has no ASR segments directory")
def assert_archive_has_no_segments_dir(ctx: dict[str, Any]) -> None:
    assert not (Path(ctx["archive"]) / str(ctx["day"]) / ".asr_segments").exists()


@then("the old local audio is pruned")
def assert_old_audio_pruned(ctx: dict[str, Any]) -> None:
    assert not list((Path(ctx["data"]) / str(ctx["day"])).glob("*.m4a"))


@then("the ASR working segments directory is removed")
def assert_segments_dir_removed(ctx: dict[str, Any]) -> None:
    assert not (Path(ctx["data"]) / str(ctx["day"]) / ".asr_segments").exists()


@then("small text artifacts remain")
def assert_text_artifacts_remain(ctx: dict[str, Any]) -> None:
    assert (Path(ctx["data"]) / str(ctx["day"]) / f"transcript_{ctx['day']}.csv").exists()


@then(parsers.parse('no destination audio or partial file exists for day "{day}"'))
def assert_no_partial_destination(ctx: dict[str, Any], day: str) -> None:
    day_dir = Path(ctx["data"]) / day
    assert not list(day_dir.glob("*.m4a"))
    assert not list(day_dir.glob(".*.tmp.*"))


@then(parsers.parse('the audio is filed under day "{day}" as "{filename}"'))
def assert_audio_filed_by_stamp(ctx: dict[str, Any], day: str, filename: str) -> None:
    assert (Path(ctx["data"]) / day / filename).exists()


@then("codex postprocessing fails because expected outputs are missing")
def assert_codex_outputs_verified(ctx: dict[str, Any]) -> None:
    assert ctx["codex_error"] is not None
    assert "expected output" in ctx["codex_error"]


@then("the scheduler run succeeds")
def assert_scheduler_run_succeeds(ctx: dict[str, Any]) -> None:
    assert ctx["lock_error"] is None
    assert ctx["scheduler_summary"]["status"] == "ok"


@then("the empty lock file is still present")
def assert_empty_lock_present(ctx: dict[str, Any]) -> None:
    assert lock_path(Path(ctx["repo"])).exists()


@then("the CLI rejects the date with a clear error")
def assert_invalid_date_rejected(ctx: dict[str, Any]) -> None:
    assert ctx["cli_code"] == 1
    assert "not a real calendar day" in ctx["cli_err"]

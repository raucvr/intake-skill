from __future__ import annotations

import json
import os
import plistlib
from datetime import datetime
from pathlib import Path
from typing import Any

from pytest_bdd import given, parsers, scenarios, then, when

from intake_skill import cron
from intake_skill.archive import archive_day, run_retention
from intake_skill.cli import doctor_payload
from intake_skill.config import IntakeConfig
from intake_skill.gmail_delivery import email_daily
from intake_skill.launchd import install_launchd
from intake_skill.scheduler import scheduled_run, state_path


scenarios("intake_pipeline.feature")


@given("a temporary intake workspace", target_fixture="ctx")
def temporary_workspace(tmp_path: Path, monkeypatch) -> dict[str, Any]:
    source = tmp_path / "source"
    data = tmp_path / "data"
    archive = tmp_path / "archive"
    repo = tmp_path / "repo"
    source.mkdir()
    repo.mkdir()
    monkeypatch.setattr("intake_skill.cli.launchd_status", lambda repo_root: {"installed": False, "loaded": False, "error": None})
    return {"source": source, "data": data, "archive": archive, "repo": repo, "config": IntakeConfig(source, data, repo, archive)}


@given("a temporary intake workspace with managed cron lines", target_fixture="ctx")
def workspace_with_cron(tmp_path: Path) -> dict[str, Any]:
    source = tmp_path / "source"
    data = tmp_path / "data"
    archive = tmp_path / "archive"
    repo = tmp_path / "repo"
    source.mkdir()
    repo.mkdir()
    current = "\n".join(
        [
            "MAILTO=me@example.com",
            cron.cron_line(repo),
            cron.email_cron_line(repo, to_email="reader@example.com"),
            "15 9 * * * echo keep",
        ]
    )
    return {"source": source, "data": data, "archive": archive, "repo": repo, "config": IntakeConfig(source, data, repo, archive), "current_crontab": current}


@given(parsers.parse('a synthetic Voice Memo exists for day "{day}"'))
def synthetic_voice_memo(ctx: dict[str, Any], day: str) -> None:
    audio = Path(ctx["source"]) / "memo.m4a"
    audio.write_bytes(b"fake-audio")
    stamp = datetime.strptime(day + "093000", "%Y%m%d%H%M%S").timestamp()
    os.utime(audio, (stamp, stamp))
    ctx["day"] = day


@given("an old local audio file has a verified archive")
def old_local_audio_with_verified_archive(ctx: dict[str, Any]) -> None:
    day = "20250401"
    day_dir = Path(ctx["data"]) / day
    day_dir.mkdir(parents=True)
    (day_dir / f"{day}_0930_watch.m4a").write_bytes(b"audio")
    (day_dir / f"transcript_{day}.csv").write_text("speaker,content\n,hello\n", encoding="utf-8")
    archive_day(Path(ctx["data"]), day, Path(ctx["archive"]), dry_run=False)
    ctx["day"] = day


@when("I run doctor against the workspace")
def run_doctor(ctx: dict[str, Any]) -> None:
    ctx["doctor"] = doctor_payload(str(ctx["source"]), str(ctx["data"]), str(ctx["repo"]), str(ctx["archive"]))


@when("I run the scheduler catch-up with mock engines and email dry-run")
def run_scheduler(ctx: dict[str, Any]) -> None:
    day = str(ctx.get("day", "20260512"))
    result = scheduled_run(
        ctx["config"],
        day,
        to_email="reader@example.com",
        from_email=None,
        token_path=Path(ctx["repo"]) / "token.json",
        asr_engine="mock",
        postprocess_engine="mock",
        mock_text="BDD synthetic transcript.",
        force=True,
        email_dry_run=True,
        now=datetime(2026, 5, 13, 9, 0, 0),
    )
    ctx.setdefault("scheduler_runs", []).append(result)
    ctx["scheduler"] = result


@when("I run the scheduler catch-up with mock engines and email dry-run again")
def run_scheduler_again(ctx: dict[str, Any]) -> None:
    run_scheduler(ctx)


@when(parsers.parse('I run the scheduler catch-up for empty day "{day}"'))
def run_empty_scheduler(ctx: dict[str, Any], day: str) -> None:
    ctx["day"] = day
    ctx["scheduler"] = scheduled_run(
        ctx["config"],
        day,
        to_email="reader@example.com",
        from_email=None,
        token_path=Path(ctx["repo"]) / "token.json",
        asr_engine="mock",
        postprocess_engine="mock",
        force=True,
        email_dry_run=True,
        now=datetime(2026, 5, 13, 9, 0, 0),
    )


@when("I build a LaunchAgent dry-run for SMTP delivery")
def launchagent_dry_run(ctx: dict[str, Any]) -> None:
    ctx["launchd"] = install_launchd(
        Path(ctx["repo"]),
        dry_run=True,
        to_email="reader@example.com",
        transport="smtp",
        smtp_user="sender@example.com",
        current_crontab=str(ctx.get("current_crontab", "")),
        plist_path=Path(ctx["repo"]) / "agent.plist",
    )


@when(parsers.parse('I dry-run email delivery for missing day "{day}"'))
def missing_email_dry_run(ctx: dict[str, Any], day: str) -> None:
    ctx["email"] = email_daily(Path(ctx["data"]), day, "reader@example.com", None, Path(ctx["repo"]) / "token.json", dry_run=True)


@when("I apply retention in the workspace")
def apply_retention(ctx: dict[str, Any]) -> None:
    ctx["retention"] = run_retention(
        Path(ctx["data"]),
        Path(ctx["source"]),
        Path(ctx["archive"]),
        Path(ctx["repo"]) / "logs",
        dry_run=False,
        now=datetime(2026, 6, 8, 9, 0, 0),
    )


@then("doctor reports source, archive, scheduler, and LaunchAgent checks")
def assert_doctor(ctx: dict[str, Any]) -> None:
    payload = ctx["doctor"]
    assert payload["checks"]["source_exists"] is True
    assert payload["checks"]["source_readable"] is True
    assert "launchd_installed" in payload["checks"]
    assert "scheduler_state_exists" in payload["checks"]
    assert "launchd" in payload
    assert "scheduler" in payload


@then(parsers.parse('the day "{day}" has audio, transcript, metadata, report, meeting notes, and archive manifest'))
def assert_day_artifacts(ctx: dict[str, Any], day: str) -> None:
    day_dir = Path(ctx["data"]) / day
    assert list(day_dir.glob("*.m4a"))
    assert (day_dir / f"transcript_{day}.csv").exists()
    assert (day_dir / f"transcript_{day}.meta.json").exists()
    assert (day_dir / f"daily_{day}.html").exists()
    assert (day_dir / "meetings" / f"meeting_{day}.md").exists()
    assert (Path(ctx["archive"]) / day / "archive_manifest.json").exists()


@then("the scheduler state records process success and email planned")
def assert_scheduler_state_success(ctx: dict[str, Any]) -> None:
    state = json.loads(state_path(Path(ctx["repo"])).read_text(encoding="utf-8"))
    day = str(ctx["day"])
    assert state["days"][day]["process"]["status"] == "success"
    assert state["days"][day]["email"]["status"] == "planned"
    assert "BDD synthetic transcript" not in json.dumps(state)


@then("the scheduler state records an empty-day process skip")
def assert_empty_day_state(ctx: dict[str, Any]) -> None:
    state = json.loads(state_path(Path(ctx["repo"])).read_text(encoding="utf-8"))
    assert state["days"][ctx["day"]]["process"]["status"] == "skipped"


@then(parsers.parse('no transcript or daily report exists for day "{day}"'))
def assert_no_empty_artifacts(ctx: dict[str, Any], day: str) -> None:
    day_dir = Path(ctx["data"]) / day
    assert not (day_dir / f"transcript_{day}.csv").exists()
    assert not (day_dir / f"daily_{day}.html").exists()


@then("the LaunchAgent plist contains 03:00, 08:00, RunAtLoad, and scheduled-run")
def assert_launchd_shape(ctx: dict[str, Any]) -> None:
    plist = plistlib.loads(str(ctx["launchd"]["plist"]).encode("utf-8"))
    assert plist["RunAtLoad"] is True
    assert {"Hour": 3, "Minute": 0} in plist["StartCalendarInterval"]
    assert {"Hour": 8, "Minute": 0} in plist["StartCalendarInterval"]
    assert "scheduled-run" in plist["ProgramArguments"]


@then("the LaunchAgent dry-run contains no password or token")
def assert_no_secret_in_launchd(ctx: dict[str, Any]) -> None:
    text = json.dumps(ctx["launchd"])
    assert "password" not in text.lower()
    assert "token" not in text.lower()


@then("the dry-run preserves unrelated cron lines and removes managed Intake cron lines")
def assert_cron_removed(ctx: dict[str, Any]) -> None:
    summary = ctx["launchd"]
    assert "echo keep" in summary["new_crontab"]
    assert "intake_skill nightly run" not in summary["new_crontab"]
    assert "intake_skill daily email" not in summary["new_crontab"]
    assert len(summary["removed_cron_lines"]) == 2


@then("email delivery is skipped because the daily HTML is missing")
def assert_email_missing_skip(ctx: dict[str, Any]) -> None:
    assert ctx["email"]["status"] == "skipped"
    assert ctx["email"]["reason"] == "daily html not found"


@then("the second scheduler run skips already processed and already sent jobs")
def assert_scheduler_idempotent(ctx: dict[str, Any]) -> None:
    second = ctx["scheduler_runs"][-1]
    assert second["steps"][0]["reason"] == "already processed"
    assert second["steps"][1]["reason"] == "already sent"


@then("old local audio is pruned while small text artifacts remain")
def assert_retention_pruned(ctx: dict[str, Any]) -> None:
    day = str(ctx["day"])
    day_dir = Path(ctx["data"]) / day
    assert ctx["retention"]["status"] == "applied"
    assert not list(day_dir.glob("*.m4a"))
    assert (day_dir / f"transcript_{day}.csv").exists()

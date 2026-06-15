from __future__ import annotations

import json
import os
import plistlib
from datetime import datetime

from intake_skill.config import IntakeConfig
from intake_skill import cron
from intake_skill.launchd import install_launchd
from intake_skill.scheduler import scheduled_run, scheduler_status, state_path


def test_launchd_dry_run_builds_plist_and_removes_managed_cron(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    current = "\n".join(
        [
            "MAILTO=me@example.com",
            cron.cron_line(repo),
            cron.email_cron_line(repo, to_email="reader@example.com"),
            "15 9 * * * echo keep",
        ]
    )

    summary = install_launchd(
        repo,
        dry_run=True,
        to_email="reader@example.com",
        transport="smtp",
        smtp_user="sender@example.com",
        current_crontab=current,
        plist_path=tmp_path / "agent.plist",
    )

    plist = plistlib.loads(str(summary["plist"]).encode("utf-8"))
    assert plist["Label"] == "com.intake-skill.scheduler"
    assert {"Hour": 3, "Minute": 0} in plist["StartCalendarInterval"]
    assert {"Hour": 8, "Minute": 0} in plist["StartCalendarInterval"]
    assert "scheduled-run" in plist["ProgramArguments"]
    assert "--smtp-user" in plist["ProgramArguments"]
    assert "password" not in str(summary).lower()
    assert "token" not in str(summary).lower()
    assert len(summary["removed_cron_lines"]) == 2
    assert "echo keep" in summary["new_crontab"]


def test_scheduled_run_force_processes_emails_and_is_idempotent(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    archive = tmp_path / "archive"
    repo = tmp_path / "repo"
    source.mkdir()
    repo.mkdir()
    day = "20260512"
    audio = source / "memo.m4a"
    audio.write_bytes(b"fake-audio")
    stamp = datetime(2026, 5, 12, 9, 30).timestamp()
    os.utime(audio, (stamp, stamp))
    config = IntakeConfig(source_dir=source, data_dir=data, repo_root=repo, archive_dir=archive)

    first = scheduled_run(
        config,
        day,
        to_email="reader@example.com",
        from_email=None,
        token_path=tmp_path / "token.json",
        transport="gmail-api",
        asr_engine="mock",
        postprocess_engine="mock",
        mock_text="Synthetic scheduler validation text.",
        force=True,
        email_dry_run=True,
        now=datetime(2026, 5, 13, 9, 0, 0),
    )
    second = scheduled_run(
        config,
        day,
        to_email="reader@example.com",
        from_email=None,
        token_path=tmp_path / "token.json",
        transport="gmail-api",
        asr_engine="mock",
        postprocess_engine="mock",
        mock_text="Synthetic scheduler validation text.",
        force=True,
        email_dry_run=True,
        now=datetime(2026, 5, 13, 9, 5, 0),
    )

    assert first["status"] == "ok"
    assert first["steps"][0]["status"] == "success"
    assert first["steps"][1]["status"] == "planned"
    assert second["steps"][0]["reason"] == "already processed"
    assert second["steps"][1]["reason"] == "already sent"
    assert (data / day / f"transcript_{day}.csv").exists()
    assert (data / day / f"transcript_{day}.meta.json").exists()
    assert (data / day / f"daily_{day}.html").exists()
    assert (data / day / "meetings" / f"meeting_{day}.md").exists()
    assert (archive / day / "archive_manifest.json").exists()
    state = json.loads(state_path(repo).read_text(encoding="utf-8"))
    assert state["days"][day]["process"]["status"] == "success"
    assert state["days"][day]["email"]["status"] == "planned"
    assert "Synthetic scheduler validation text" not in json.dumps(state)
    assert scheduler_status(repo)["state_exists"] is True


def test_scheduled_run_empty_day_records_skip_without_email_success(tmp_path) -> None:
    source = tmp_path / "source"
    repo = tmp_path / "repo"
    source.mkdir()
    repo.mkdir()
    config = IntakeConfig(source_dir=source, data_dir=tmp_path / "data", repo_root=repo, archive_dir=tmp_path / "archive")

    summary = scheduled_run(
        config,
        "20260512",
        to_email="reader@example.com",
        from_email=None,
        token_path=tmp_path / "token.json",
        asr_engine="mock",
        postprocess_engine="mock",
        force=True,
        email_dry_run=True,
        now=datetime(2026, 5, 13, 9, 0, 0),
    )

    assert summary["steps"][0]["status"] == "skipped"
    assert summary["steps"][1]["status"] == "planned"
    state = json.loads(state_path(repo).read_text(encoding="utf-8"))
    assert state["days"]["20260512"]["process"]["status"] == "skipped"
    email_state = state["days"]["20260512"]["email"]
    assert email_state["status"] == "planned"
    assert email_state["summary"]["empty_day_notice"] is True
    assert email_state["summary"]["subject"] == "Daily Intake 20260512: no recordings"

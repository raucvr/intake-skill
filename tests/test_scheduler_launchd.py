from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from intake_skill.config import IntakeConfig
from intake_skill import cron, scheduler as scheduler_module
from intake_skill.launchd import install_launchd
from intake_skill.scheduler import lock_path, scheduled_run, scheduler_lock, scheduler_status, state_path


def _start_lock_holder(repo: Path) -> subprocess.Popen[str]:
    source_root = Path(__file__).resolve().parents[1] / "src"
    env = os.environ.copy()
    existing_pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(source_root) if not existing_pythonpath else f"{source_root}{os.pathsep}{existing_pythonpath}"
    script = """
from pathlib import Path
import sys
from intake_skill.scheduler import scheduler_lock

with scheduler_lock(Path(sys.argv[1])):
    print("locked", flush=True)
    sys.stdin.read(1)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(repo)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert process.stdout is not None
    ready = process.stdout.readline().strip()
    if ready != "locked":
        stderr = process.stderr.read() if process.stderr is not None else ""
        process.kill()
        process.wait(timeout=5)
        raise AssertionError(f"lock holder failed to start: {stderr}")
    return process


def _release_lock_holder(process: subprocess.Popen[str]) -> None:
    if process.poll() is None:
        assert process.stdin is not None
        process.stdin.write("\n")
        process.stdin.flush()
    _, stderr = process.communicate(timeout=5)
    assert process.returncode == 0, stderr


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
        postprocess_engine="claude",
        current_crontab=current,
        plist_path=tmp_path / "agent.plist",
    )

    plist = plistlib.loads(str(summary["plist"]).encode("utf-8"))
    assert plist["Label"] == "com.intake-skill.scheduler"
    assert {"Hour": 3, "Minute": 0} in plist["StartCalendarInterval"]
    assert {"Hour": 8, "Minute": 0} in plist["StartCalendarInterval"]
    assert "scheduled-run" in plist["ProgramArguments"]
    assert "--smtp-user" in plist["ProgramArguments"]
    assert "--postprocess-engine" in plist["ProgramArguments"]
    assert "claude" in plist["ProgramArguments"]
    assert "--catchup-days" in plist["ProgramArguments"]
    assert plist["ProgramArguments"][plist["ProgramArguments"].index("--catchup-days") + 1] == "3"
    assert summary["postprocess_engine"] == "claude"
    assert "password" not in str(summary).lower()
    assert "token" not in str(summary).lower()
    assert len(summary["removed_cron_lines"]) == 2
    assert "echo keep" in summary["new_crontab"]


def test_launchd_dry_run_does_not_require_crontab_access(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        "intake_skill.launchd.read_current_crontab",
        lambda: (_ for _ in ()).throw(PermissionError("crontab unavailable")),
    )

    summary = install_launchd(
        tmp_path / "repo",
        dry_run=True,
        to_email="reader@example.com",
        plist_path=tmp_path / "agent.plist",
    )

    assert summary["dry_run"] is True
    assert summary["removed_cron_lines"] == []
    assert summary["new_crontab"] == ""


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
    assert lock_path(repo).exists()
    assert scheduler_status(repo)["lock_active"] is False


@pytest.mark.parametrize("contents", ["", "not-json"])
def test_scheduler_lock_immediately_reuses_unlocked_empty_or_corrupt_file(tmp_path, contents) -> None:
    repo = tmp_path / "repo"
    path = lock_path(repo)
    path.parent.mkdir(parents=True)
    path.write_text(contents, encoding="utf-8")

    with scheduler_lock(repo):
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["pid"] == os.getpid()

    assert path.exists()
    status = scheduler_status(repo)
    assert status["lock_exists"] is True
    assert status["lock_active"] is False
    assert status["lock_pid"] is None


def test_scheduler_status_ignores_live_pid_metadata_without_kernel_lock(tmp_path) -> None:
    repo = tmp_path / "repo"
    path = lock_path(repo)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"pid": os.getpid(), "created_at": "stale"}), encoding="utf-8")

    status = scheduler_status(repo)

    assert status["lock_exists"] is True
    assert status["lock_active"] is False
    assert status["lock_pid"] is None
    with scheduler_lock(repo):
        pass


def test_kernel_lock_refuses_real_concurrent_holder_and_status_reports_active(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    holder = _start_lock_holder(repo)
    try:
        status = scheduler_status(repo)
        assert status["lock_exists"] is True
        assert status["lock_active"] is True
        assert status["lock_pid"] == holder.pid
        with pytest.raises(RuntimeError, match=rf"scheduler lock is active for pid {holder.pid}"):
            with scheduler_lock(repo):
                pass
    finally:
        _release_lock_holder(holder)

    assert lock_path(repo).exists()
    assert scheduler_status(repo)["lock_active"] is False


def test_kernel_releases_scheduler_lock_when_holder_process_crashes(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    holder = _start_lock_holder(repo)
    assert scheduler_status(repo)["lock_active"] is True

    holder.kill()
    holder.wait(timeout=5)

    status = scheduler_status(repo)
    assert status["lock_exists"] is True
    assert status["lock_active"] is False
    assert status["lock_pid"] is None
    with scheduler_lock(repo):
        pass
    assert scheduler_status(repo)["lock_active"] is False


def test_scheduler_lock_retries_a_transient_status_probe(tmp_path, monkeypatch) -> None:
    attempts = iter((False, True))
    monkeypatch.setattr(scheduler_module, "_try_acquire_kernel_lock", lambda handle: next(attempts))

    with scheduler_lock(tmp_path / "repo"):
        pass


def test_catchup_checkpoints_completed_days_before_later_interruption(tmp_path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    config = IntakeConfig(
        source_dir=tmp_path / "source",
        data_dir=tmp_path / "data",
        repo_root=repo,
        archive_dir=tmp_path / "archive",
    )

    def fake_run_day(config, day, **kwargs):  # noqa: ANN001, ANN003
        if day == "20260512":
            raise KeyboardInterrupt("simulated shutdown")
        return {"command": "run-day", "day": day, "steps": []}

    monkeypatch.setattr(scheduler_module, "run_day_pipeline", fake_run_day)
    monkeypatch.setattr(
        scheduler_module,
        "email_daily",
        lambda *args, **kwargs: {"command": "email-daily", "status": "planned", "dry_run": True},
    )

    with pytest.raises(KeyboardInterrupt, match="simulated shutdown"):
        scheduled_run(
            config,
            "20260512",
            to_email="reader@example.com",
            from_email=None,
            token_path=tmp_path / "token.json",
            force=True,
            email_dry_run=True,
            catchup_days=2,
            now=datetime(2026, 5, 13, 9, 0, 0),
        )

    state = json.loads(state_path(repo).read_text(encoding="utf-8"))
    assert state["days"]["20260511"]["process"]["status"] == "success"
    assert state["days"]["20260511"]["email"]["status"] == "planned"
    assert "20260512" not in state["days"]


def test_scheduled_run_catchup_window_processes_missed_days(tmp_path) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    archive = tmp_path / "archive"
    repo = tmp_path / "repo"
    source.mkdir()
    repo.mkdir()
    for day_number in (10, 11, 12):
        audio = source / f"memo{day_number}.m4a"
        audio.write_bytes(b"fake-audio")
        stamp = datetime(2026, 5, day_number, 9, 30).timestamp()
        os.utime(audio, (stamp, stamp))
    config = IntakeConfig(source_dir=source, data_dir=data, repo_root=repo, archive_dir=archive)

    summary = scheduled_run(
        config,
        "20260512",
        to_email="reader@example.com",
        from_email=None,
        token_path=tmp_path / "token.json",
        asr_engine="mock",
        postprocess_engine="mock",
        mock_text="Catch-up window validation text.",
        force=True,
        email_dry_run=True,
        catchup_days=3,
        now=datetime(2026, 5, 13, 9, 0, 0),
    )

    assert summary["days"] == ["20260510", "20260511", "20260512"]
    state = json.loads(state_path(repo).read_text(encoding="utf-8"))
    for day in ("20260510", "20260511", "20260512"):
        assert state["days"][day]["process"]["status"] == "success"
        assert state["days"][day]["email"]["status"] == "planned"
        assert (data / day / f"daily_{day}.html").exists()


def test_scheduled_run_catchup_window_skips_completed_days(tmp_path) -> None:
    source = tmp_path / "source"
    repo = tmp_path / "repo"
    source.mkdir()
    repo.mkdir()
    audio = source / "memo.m4a"
    audio.write_bytes(b"fake-audio")
    stamp = datetime(2026, 5, 12, 9, 30).timestamp()
    os.utime(audio, (stamp, stamp))
    config = IntakeConfig(source_dir=source, data_dir=tmp_path / "data", repo_root=repo, archive_dir=tmp_path / "archive")
    state_file = state_path(repo)
    state_file.parent.mkdir(parents=True)
    state_file.write_text(
        json.dumps(
            {
                "version": 1,
                "days": {
                    "20260511": {
                        "process": {"status": "success"},
                        "email": {"status": "sent"},
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    summary = scheduled_run(
        config,
        "20260512",
        to_email="reader@example.com",
        from_email=None,
        token_path=tmp_path / "token.json",
        asr_engine="mock",
        postprocess_engine="mock",
        mock_text="Catch-up idempotency text.",
        force=True,
        email_dry_run=True,
        catchup_days=3,
        now=datetime(2026, 5, 13, 9, 0, 0),
    )

    day_11_steps = [step for step in summary["steps"] if step.get("day") == "20260511"]
    assert [step["status"] for step in day_11_steps] == ["skipped", "skipped"]
    assert day_11_steps[0]["reason"] == "already processed"
    assert day_11_steps[1]["reason"] == "already sent"
    state = json.loads(state_path(repo).read_text(encoding="utf-8"))
    assert state["days"]["20260512"]["process"]["status"] == "success"


def test_retention_failure_keeps_process_success(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    repo = tmp_path / "repo"
    source.mkdir()
    repo.mkdir()
    audio = source / "memo.m4a"
    audio.write_bytes(b"fake-audio")
    stamp = datetime(2026, 5, 12, 9, 30).timestamp()
    os.utime(audio, (stamp, stamp))
    config = IntakeConfig(source_dir=source, data_dir=tmp_path / "data", repo_root=repo, archive_dir=tmp_path / "archive")

    def broken_retention(*args, **kwargs):  # noqa: ANN002, ANN003
        raise OSError("simulated iCloud read failure")

    monkeypatch.setattr("intake_skill.scheduler.run_retention", broken_retention)

    summary = scheduled_run(
        config,
        "20260512",
        to_email="reader@example.com",
        from_email=None,
        token_path=tmp_path / "token.json",
        asr_engine="mock",
        postprocess_engine="mock",
        mock_text="Retention isolation text.",
        force=True,
        email_dry_run=True,
        now=datetime(2026, 5, 13, 9, 0, 0),
    )

    assert summary["status"] == "ok"
    state = json.loads(state_path(repo).read_text(encoding="utf-8"))
    assert state["days"]["20260512"]["process"]["status"] == "success"
    retention_steps = [step for step in state["days"]["20260512"]["process"]["summary"]["steps"] if step.get("command") == "retention"]
    assert retention_steps[0]["status"] == "warning"
    assert "simulated iCloud read failure" in retention_steps[0]["error"]


def test_dry_run_planned_email_does_not_suppress_real_send(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    data = tmp_path / "data"
    repo = tmp_path / "repo"
    source.mkdir()
    repo.mkdir()
    audio = source / "memo.m4a"
    audio.write_bytes(b"fake-audio")
    stamp = datetime(2026, 5, 12, 9, 30).timestamp()
    os.utime(audio, (stamp, stamp))
    config = IntakeConfig(source_dir=source, data_dir=data, repo_root=repo, archive_dir=tmp_path / "archive")
    day = "20260512"

    dry = scheduled_run(
        config,
        day,
        to_email="reader@example.com",
        from_email=None,
        token_path=tmp_path / "token.json",
        asr_engine="mock",
        postprocess_engine="mock",
        mock_text="Dry-run then real send text.",
        force=True,
        email_dry_run=True,
        now=datetime(2026, 5, 13, 9, 0, 0),
    )
    assert dry["steps"][1]["status"] == "planned"

    sent_messages = []

    def fake_dispatch(message, transport, token_path, smtp_user, smtp_keychain_service):  # noqa: ANN001
        sent_messages.append(message)
        return {"gmail_message_id": "stub-id", "gmail_thread_id": "stub-thread"}

    monkeypatch.setattr("intake_skill.gmail_delivery._dispatch_email", fake_dispatch)

    real = scheduled_run(
        config,
        day,
        to_email="reader@example.com",
        from_email=None,
        token_path=tmp_path / "token.json",
        asr_engine="mock",
        postprocess_engine="mock",
        mock_text="Dry-run then real send text.",
        force=True,
        email_dry_run=False,
        now=datetime(2026, 5, 13, 9, 5, 0),
    )

    email_steps = [step for step in real["steps"] if step["command"] == "email"]
    assert email_steps[0]["status"] == "sent"
    assert len(sent_messages) == 1
    assert sent_messages[0]["Subject"] == f"Daily Intake {day}"
    state = json.loads(state_path(repo).read_text(encoding="utf-8"))
    assert state["days"][day]["email"]["status"] == "sent"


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

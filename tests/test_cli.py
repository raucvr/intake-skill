from __future__ import annotations

import importlib
import json
from datetime import datetime


cli = importlib.import_module("intake_skill.cli")


def test_parser_accepts_required_commands() -> None:
    parser = cli.build_parser()
    assert parser.parse_args(["doctor"]).command == "doctor"
    sync_args = parser.parse_args(["sync", "--dry-run", "--date", "20260512"])
    assert sync_args.dry_run is True
    assert sync_args.date == "20260512"
    asr_args = parser.parse_args(["asr", "--engine", "mock", "--mock-text", "installer text"])
    assert asr_args.engine == "mock"
    assert asr_args.language == "auto"
    assert asr_args.mock_text == "installer text"
    assert parser.parse_args(["asr", "--language", "Japanese"]).language == "Japanese"
    assert parser.parse_args(["asr"]).engine == "mlx"
    assert parser.parse_args(["postprocess", "--engine", "codex"]).engine == "codex"
    assert parser.parse_args(["postprocess"]).engine == "codex"
    assert parser.parse_args(["run-day", "--asr-engine", "mock", "--postprocess-engine", "mock"]).command == "run-day"
    run_day_defaults = parser.parse_args(["run-day"])
    assert run_day_defaults.asr_engine == "mlx"
    assert run_day_defaults.asr_language == "auto"
    assert run_day_defaults.postprocess_engine == "codex"
    assert parser.parse_args(["run-day", "--asr-language", "Chinese"]).asr_language == "Chinese"
    archive_args = parser.parse_args(["archive-day", "--date", "yesterday", "--dry-run"])
    assert archive_args.command == "archive-day"
    assert archive_args.date == "yesterday"
    assert archive_args.dry_run is True
    retention_args = parser.parse_args(["retention", "--dry-run", "--hot-days", "30", "--cloud-days", "365"])
    assert retention_args.command == "retention"
    assert retention_args.dry_run is True
    assert retention_args.hot_days == 30
    assert retention_args.cloud_days == 365
    assert parser.parse_args(["install-cron", "--dry-run"]).dry_run is True
    gmail_args = parser.parse_args(["gmail-auth", "--credentials", "credentials.json"])
    assert gmail_args.command == "gmail-auth"
    assert gmail_args.credentials == "credentials.json"
    email_args = parser.parse_args(["email-daily", "--date", "yesterday", "--to", "me@example.com", "--dry-run"])
    assert email_args.command == "email-daily"
    assert email_args.to == "me@example.com"
    assert email_args.dry_run is True
    smtp_email_args = parser.parse_args(["email-daily", "--transport", "smtp", "--smtp-user", "sender@example.com"])
    assert smtp_email_args.transport == "smtp"
    assert smtp_email_args.smtp_user == "sender@example.com"
    smtp_auth_args = parser.parse_args(["smtp-auth", "--user", "sender@example.com", "--password-stdin"])
    assert smtp_auth_args.command == "smtp-auth"
    assert smtp_auth_args.password_stdin is True
    email_cron_args = parser.parse_args(["install-email-cron", "--dry-run", "--to", "reader@example.com"])
    assert email_cron_args.command == "install-email-cron"
    assert email_cron_args.dry_run is True
    assert email_cron_args.to == "reader@example.com"
    smtp_email_cron_args = parser.parse_args(["install-email-cron", "--dry-run", "--to", "reader@example.com", "--transport", "smtp", "--smtp-user", "sender@example.com"])
    assert smtp_email_cron_args.transport == "smtp"
    assert smtp_email_cron_args.smtp_user == "sender@example.com"
    scheduled_args = parser.parse_args(["scheduled-run", "--force", "--email-dry-run", "--asr-engine", "mock", "--postprocess-engine", "mock"])
    assert scheduled_args.command == "scheduled-run"
    assert scheduled_args.date == "yesterday"
    assert scheduled_args.force is True
    assert scheduled_args.email_dry_run is True
    launchd_args = parser.parse_args(["install-launchd", "--dry-run", "--to", "reader@example.com", "--transport", "smtp", "--smtp-user", "sender@example.com"])
    assert launchd_args.command == "install-launchd"
    assert launchd_args.dry_run is True
    assert launchd_args.transport == "smtp"
    assert parser.parse_args(["scheduler-status"]).command == "scheduler-status"
    assert parser.parse_args(["uninstall-launchd", "--dry-run"]).command == "uninstall-launchd"
    dashboard_args = parser.parse_args(["dashboard", "--port", "8766"])
    assert dashboard_args.command == "dashboard"
    assert dashboard_args.port == 8766
    assert parser.parse_args(["make-sample-audio", "--seconds", "1"]).seconds == 1


def test_resolve_day_accepts_absolute_and_relative_dates() -> None:
    now = datetime(2026, 6, 3, 3, 0, 0)
    assert cli.resolve_day("20260512", now=now) == "20260512"
    assert cli.resolve_day("today", now=now) == "20260603"
    assert cli.resolve_day("yesterday", now=now) == "20260602"
    assert cli.resolve_day(None, now=now) is None
    try:
        cli.resolve_day("last-week", now=now)
    except ValueError as exc:
        assert "YYYYMMDD, today, or yesterday" in str(exc)
    else:
        raise AssertionError("invalid date should fail")


def test_doctor_cli_outputs_json(tmp_path, capsys) -> None:
    code = cli.main([
        "doctor",
        "--source",
        str(tmp_path),
        "--data-dir",
        str(tmp_path / "data"),
        "--repo-root",
        str(tmp_path),
        "--archive-dir",
        str(tmp_path / "archive"),
    ])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "doctor"
    assert payload["checks"]["source_exists"] is True
    assert payload["checks"]["source_readable"] is True
    assert payload["checks"]["archive_parent_exists"] is True
    assert payload["source_error"] is None
    assert payload["data_dir"] == str(tmp_path / "data")
    assert payload["archive_dir"] == str(tmp_path / "archive")


def test_doctor_uses_launchd_smtp_user_for_keychain_check(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    source.mkdir()
    seen: dict[str, str | None] = {}

    monkeypatch.setattr(
        cli,
        "launchd_status",
        lambda repo_root: {
            "installed": True,
            "loaded": True,
            "error": None,
            "program_arguments": ["python", "-m", "intake_skill", "scheduled-run", "--smtp-user", "sender@example.com"],
        },
    )
    monkeypatch.setattr(cli, "scheduler_status", lambda repo_root: {"state_exists": False})
    monkeypatch.setattr(cli, "read_current_crontab", lambda: "")

    def fake_smtp_exists(user: str | None, service: str) -> bool:
        seen["user"] = user
        seen["service"] = service
        return True

    monkeypatch.setattr(cli, "smtp_app_password_exists", fake_smtp_exists)

    payload = cli.doctor_payload(str(source), str(tmp_path / "data"), str(tmp_path), str(tmp_path / "archive"))

    assert payload["checks"]["smtp_app_password_exists"] is True
    assert seen["user"] == "sender@example.com"


def test_archive_day_cli_uses_explicit_archive_dir(tmp_path, capsys) -> None:
    data = tmp_path / "data"
    day_dir = data / "20260512"
    day_dir.mkdir(parents=True)
    (day_dir / "20260512_0930_watch.m4a").write_bytes(b"audio")

    code = cli.main([
        "archive-day",
        "--date",
        "20260512",
        "--data-dir",
        str(data),
        "--archive-dir",
        str(tmp_path / "archive"),
        "--repo-root",
        str(tmp_path),
        "--dry-run",
    ])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "archive-day"
    assert payload["status"] == "planned"
    assert payload["audio_count"] == 1


def test_retention_cli_dry_run_outputs_plan(tmp_path, capsys) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()

    code = cli.main([
        "retention",
        "--dry-run",
        "--source",
        str(tmp_path / "source"),
        "--data-dir",
        str(tmp_path / "data"),
        "--archive-dir",
        str(archive_dir),
        "--repo-root",
        str(tmp_path),
    ])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "retention"
    assert payload["status"] == "planned"

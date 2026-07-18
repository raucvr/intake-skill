from __future__ import annotations

import argparse
import importlib
import io
import json
import sys
from datetime import datetime
from types import SimpleNamespace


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
    assert parser.parse_args(["postprocess", "--engine", "claude"]).engine == "claude"
    assert parser.parse_args(["postprocess"]).engine == "codex"
    assert parser.parse_args(["run-day", "--asr-engine", "mock", "--postprocess-engine", "claude"]).postprocess_engine == "claude"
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
    launchd_args = parser.parse_args(["install-launchd", "--dry-run", "--to", "reader@example.com", "--transport", "smtp", "--smtp-user", "sender@example.com", "--postprocess-engine", "claude"])
    assert launchd_args.command == "install-launchd"
    assert launchd_args.dry_run is True
    assert launchd_args.transport == "smtp"
    assert launchd_args.postprocess_engine == "claude"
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


def test_asr_and_postprocess_cli_execute_mock_engines(tmp_path, capsys) -> None:
    day = "20260512"
    data_dir = tmp_path / "data"
    day_dir = data_dir / day
    day_dir.mkdir(parents=True)
    (day_dir / "20260512_0930_watch.m4a").write_bytes(b"audio")

    asr_code = cli.main([
        "asr",
        "--engine",
        "mock",
        "--mock-text",
        "CLI smoke transcript.",
        "--date",
        day,
        "--source",
        str(tmp_path),
        "--data-dir",
        str(data_dir),
        "--repo-root",
        str(tmp_path),
        "--archive-dir",
        str(tmp_path / "archive"),
    ])

    assert asr_code == 0
    asr_payload = json.loads(capsys.readouterr().out)
    assert asr_payload["command"] == "asr"
    assert asr_payload["engine"] == "mock"
    assert asr_payload["row_count"] == 1

    postprocess_code = cli.main([
        "postprocess",
        "--engine",
        "mock",
        "--date",
        day,
        "--source",
        str(tmp_path),
        "--data-dir",
        str(data_dir),
        "--repo-root",
        str(tmp_path),
        "--archive-dir",
        str(tmp_path / "archive"),
    ])

    assert postprocess_code == 0
    postprocess_payload = json.loads(capsys.readouterr().out)
    assert postprocess_payload["command"] == "postprocess"
    assert postprocess_payload["engine"] == "mock"
    assert (day_dir / f"daily_{day}.html").exists()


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


def test_install_email_cron_cli_dry_run_end_to_end(tmp_path, capsys) -> None:
    code = cli.main([
        "install-email-cron",
        "--dry-run",
        "--to",
        "reader@example.com",
        "--source",
        str(tmp_path / "source"),
        "--data-dir",
        str(tmp_path / "data"),
        "--repo-root",
        str(tmp_path),
        "--archive-dir",
        str(tmp_path / "archive"),
    ])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "install-email-cron"
    assert payload["dry_run"] is True
    assert payload["to"] == "reader@example.com"
    assert payload["cron_line"].startswith("0 8 * * *")
    assert "-m intake_skill email-daily" in payload["cron_line"]


def test_install_launchd_cli_dry_run_carries_postprocess_engine(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr("intake_skill.launchd.read_current_crontab", lambda: "")

    code = cli.main([
        "install-launchd",
        "--dry-run",
        "--to",
        "reader@example.com",
        "--postprocess-engine",
        "claude",
        "--source",
        str(tmp_path / "source"),
        "--data-dir",
        str(tmp_path / "data"),
        "--repo-root",
        str(tmp_path),
        "--archive-dir",
        str(tmp_path / "archive"),
    ])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "install-launchd"
    assert payload["postprocess_engine"] == "claude"
    arguments = payload["program_arguments"]
    engine_index = arguments.index("--postprocess-engine")
    assert arguments[engine_index + 1] == "claude"
    assert "claude" in payload["plist"]


def test_install_launchd_cli_dry_run_defaults_to_codex_engine(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr("intake_skill.launchd.read_current_crontab", lambda: "")

    code = cli.main([
        "install-launchd",
        "--dry-run",
        "--to",
        "reader@example.com",
        "--source",
        str(tmp_path / "source"),
        "--data-dir",
        str(tmp_path / "data"),
        "--repo-root",
        str(tmp_path),
        "--archive-dir",
        str(tmp_path / "archive"),
    ])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    arguments = payload["program_arguments"]
    engine_index = arguments.index("--postprocess-engine")
    assert arguments[engine_index + 1] == "codex"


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


def test_command_handlers_match_parser_subcommands() -> None:
    parser = cli.build_parser()
    subparsers_action = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
    assert set(subparsers_action.choices) == set(cli.COMMAND_HANDLERS)


def test_all_subcommands_execute_through_run(monkeypatch, tmp_path) -> None:
    """Every parser subcommand must dispatch through cli.run without touching host services."""
    source = tmp_path / "source"
    data = tmp_path / "data"
    repo = tmp_path / "repo"
    archive = tmp_path / "archive"
    for path in (source, data, repo, archive):
        path.mkdir(parents=True, exist_ok=True)
    common = ["--source", str(source), "--data-dir", str(data), "--repo-root", str(repo), "--archive-dir", str(archive)]

    def stub(summary):
        return lambda *args, **kwargs: dict(summary)

    monkeypatch.setattr(cli, "run_asr", stub({"command": "asr", "status": "ok"}))
    monkeypatch.setattr(cli, "run_postprocess", stub({"command": "postprocess", "status": "ok"}))
    monkeypatch.setattr(cli, "run_day_pipeline", stub({"command": "run-day", "status": "ok"}))
    monkeypatch.setattr(cli, "archive_day", stub({"command": "archive-day", "status": "planned"}))
    monkeypatch.setattr(cli, "run_retention", stub({"command": "retention", "status": "planned"}))
    monkeypatch.setattr(cli, "append_cron", stub({"command": "install-cron", "status": "planned"}))
    monkeypatch.setattr(cli, "replace_managed_email_cron", stub({"command": "install-email-cron", "status": "planned"}))
    monkeypatch.setattr(cli, "gmail_auth", stub({"command": "gmail-auth", "status": "ok"}))
    monkeypatch.setattr(cli, "store_smtp_app_password", stub({"command": "smtp-auth", "status": "stored"}))
    monkeypatch.setattr(cli, "email_daily", stub({"command": "email-daily", "status": "skipped"}))
    monkeypatch.setattr(cli, "scheduled_run", stub({"command": "scheduled-run", "status": "ok"}))
    monkeypatch.setattr(cli, "install_launchd", stub({"command": "install-launchd", "status": "planned"}))
    monkeypatch.setattr(cli, "uninstall_launchd", stub({"command": "uninstall-launchd", "status": "planned"}))
    monkeypatch.setattr(cli, "serve_dashboard", lambda *args, **kwargs: SimpleNamespace(url="http://127.0.0.1:8765"))
    monkeypatch.setattr(cli, "make_sample_audio", stub({"command": "make-sample-audio", "status": "ok"}))
    monkeypatch.setattr(cli, "doctor_payload", stub({"command": "doctor", "status": "ok"}))
    monkeypatch.setattr(cli, "sync_voice_memos", stub({"command": "sync", "status": "ok"}))
    monkeypatch.setattr(cli, "launchd_status", stub({"installed": False, "loaded": False, "error": None}))
    monkeypatch.setattr(cli, "scheduler_status", stub({"command": "scheduler-status", "state_exists": False}))
    monkeypatch.setattr(sys, "stdin", io.StringIO("app-password"))

    argv_by_command = {
        "doctor": ["doctor", *common],
        "sync": ["sync", "--date", "20260512", "--dry-run", *common],
        "asr": ["asr", "--date", "20260512", "--engine", "mock", *common],
        "postprocess": ["postprocess", "--date", "20260512", "--engine", "mock", *common],
        "run-day": ["run-day", "--date", "20260512", "--asr-engine", "mock", "--postprocess-engine", "mock", *common],
        "archive-day": ["archive-day", "--date", "20260512", "--dry-run", *common],
        "retention": ["retention", "--dry-run", *common],
        "install-cron": ["install-cron", "--dry-run", *common],
        "install-email-cron": ["install-email-cron", "--dry-run", "--to", "reader@example.com", *common],
        "gmail-auth": ["gmail-auth"],
        "smtp-auth": ["smtp-auth", "--user", "sender@example.com", "--password-stdin"],
        "email-daily": ["email-daily", "--date", "20260512", "--to", "reader@example.com", "--dry-run", *common],
        "scheduled-run": [
            "scheduled-run",
            "--date",
            "20260512",
            "--catchup-days",
            "3",
            "--force",
            "--email-dry-run",
            "--asr-engine",
            "mock",
            "--postprocess-engine",
            "mock",
            *common,
        ],
        "install-launchd": ["install-launchd", "--dry-run", "--to", "reader@example.com", "--postprocess-engine", "claude", *common],
        "scheduler-status": ["scheduler-status", *common],
        "uninstall-launchd": ["uninstall-launchd", "--dry-run", *common],
        "dashboard": ["dashboard", *common],
        "make-sample-audio": ["make-sample-audio", "--output", str(tmp_path / "sample.wav"), *common],
    }
    parser = cli.build_parser()
    assert set(argv_by_command) == set(cli.COMMAND_HANDLERS)
    for command, argv in argv_by_command.items():
        summary = cli.run(parser.parse_args(argv))
        assert summary.get("command") == command, command
